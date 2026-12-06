// Explicit repository test manifest: independent of protected untracked mock files.
import { spawnSync } from 'node:child_process';
const names = ['ai-actions', 'ai-analysis', 'ai-chat', 'api', 'components', 'creation', 'deletion', 'filter', 'proxy', 'session'];
const result = spawnSync(process.execPath, ['--test', ...names.map((name) => `tests/${name}.test.js`)], { stdio: 'inherit', windowsHide: true });
process.exitCode = result.status ?? 1;
