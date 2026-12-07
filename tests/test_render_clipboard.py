"""Windows clipboard smoke tests using only an in-memory synthetic DPAPI fixture."""
import base64
from pathlib import Path
import re
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI/OLE only")
ROOT = Path(__file__).resolve().parents[1]
MARKER = "synthetic-sensitive-marker"
URI = f"postgresql://render_app:{MARKER}%40encoded@localhost/neondb?sslmode=verify-full&channel_binding=require"


@pytest.mark.parametrize("case,code", [
    ("success", "RENDER_CLIPBOARD_OK"),
    ("mismatch", "RENDER_CLIPBOARD_VERIFY_FAILED"),
    ("write", "RENDER_CLIPBOARD_WRITE_FAILED"),
    ("offline", "RENDER_CLIPBOARD_OFFLINE_RESULT_FAILED"),
    ("decrypt", "RENDER_CLIPBOARD_DPAPI_DECRYPT_FAILED"),
    ("safety", "RENDER_CLIPBOARD_SAFETY_FAILED"),
    ("tls", "RENDER_CLIPBOARD_URI_POLICY_FAILED"),
    ("production", "RENDER_CLIPBOARD_PRODUCTION_VALIDATOR_FAILED"),
    ("preflight", "RENDER_PREFLIGHT_OK"),
])
def test_helper_with_synthetic_fixture(case, code):
    source = (ROOT / "scripts/Copy-NeonRuntimeForRender.ps1").read_text()
    # Replace only external credential-store/validator dependencies. Actual
    # SecureString DPAPI roundtrip, URI transformation, OLE, verification and
    # cleanup run through the real helper. Never open real credential files.
    # Keep the real dot-sourced helper's typed parameters in scope. This catches
    # the case-insensitive $Directory switch / $directory path collision.
    acl_helper = str(ROOT / "scripts/NeonCredentialAcl.ps1").replace("'", "''")
    source = source.replace(". (Join-Path $PSScriptRoot 'NeonCredentialAcl.ps1')", ". '" + acl_helper + "'")
    source = re.sub(r"(?m)^\s*Assert-NeonCredentialAcl -LiteralPath[^\r\n]*", "# isolated ACL fixture", source)
    source = source.replace("[IO.File]::ReadAllText($file)", "$syntheticCipher")
    metadata = "$metadata='{\"validated_offline\":true}'; $LASTEXITCODE=0"
    if case == "offline":
        metadata = "$metadata='{}'; $LASTEXITCODE=1"
    source = re.sub(r"(?m)^\s*\$metadata=& powershell.exe[^\r\n]*", lambda _: metadata, source)
    source = source.replace("AddSeconds(90)", "AddMilliseconds(30)")
    production = "throw '" + MARKER + "'" if case == "production" else "# isolated engine fixture"
    source = source.replace("    Test-ProductionRuntimeUri $renderUri", "    " + production)
    expected = URI.replace("postgresql://", "postgresql+psycopg://", 1)
    expected64 = base64.b64encode(expected.encode()).decode()
    source = source.replace("$stage='VERIFY'", "$stage='VERIFY'; $expected=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + expected64 + "')); if (-not [String]::Equals($renderUri,$expected,[StringComparison]::Ordinal)) { throw 'Synthetic URI transformation assertion failed' }", 1)
    if case == "mismatch":
        source = source.replace("[Windows.Forms.Clipboard]::GetText()", "'synthetic-readback-mismatch'", 1)
    if case == "write":
        source = source.replace("[Windows.Forms.Clipboard]::SetText($renderUri)", "throw '" + MARKER + "'")
    if case == "preflight":
        # Any helper clipboard write during PreflightOnly must fail this test.
        source = source.replace("[Windows.Forms.Clipboard]::SetText($renderUri)", "throw 'Forbidden clipboard write'")
    raw = URI.replace("verify-full", "disable") if case == "tls" else URI
    raw64 = base64.b64encode(raw.encode()).decode()
    source64 = base64.b64encode(source.encode()).decode()
    argument = "" if case == "safety" else "-ClipboardHistoryAndSyncDisabled"
    if case == "preflight":
        argument = "-PreflightOnly"
    final_check = "if ([Windows.Forms.Clipboard]::ContainsText()) { throw 'Synthetic cleanup assertion failed' }"
    if case == "preflight":
        final_check = "if ([Windows.Forms.Clipboard]::GetText() -cne 'synthetic-start') { throw 'Preflight modified clipboard' }"
    corrupt = "$syntheticCipher='invalid-synthetic-cipher'" if case == "decrypt" else ""
    command = f"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms
[Windows.Forms.Clipboard]::SetText('synthetic-start')
try {{
    $synthetic=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{raw64}'))
    $fixture=ConvertTo-SecureString $synthetic -AsPlainText -Force
    try {{ $syntheticCipher=ConvertFrom-SecureString $fixture }} finally {{ $fixture.Dispose() }}
    {corrupt}
    $source=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{source64}'))
    & ([ScriptBlock]::Create($source)) {argument}
    {final_check}
}} finally {{ [Windows.Forms.Clipboard]::Clear() }}
"""
    encoded = base64.b64encode(command.encode("utf-16-le")).decode()
    result = subprocess.run(
        ["powershell.exe", "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        input="", capture_output=True, text=True, timeout=20,
    )
    output = result.stdout + result.stderr
    assert MARKER not in output and URI not in output
    assert "postgresql://" not in output and "postgresql+psycopg://" not in output
    assert code in output
    assert (result.returncode == 0) == (case in ("success", "preflight"))
    if case != "success":
        assert "RENDER_CLIPBOARD_OK" not in output
    else:
        assert "Clipboard cleanup completed" in output
    if case == "preflight":
        assert "RENDER_PREFLIGHT_PRODUCTION_OK" in output
