"""Fail-closed, OID-independent PostgreSQL 17 after-002 catalog contract.

This is not a migration or a generic resume facility. The reviewed reference is
produced from the unchanged baseline/001/002 on a separate non-superuser lab.
"""
import hashlib
import json
from contextlib import nullcontext
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
REFERENCE=ROOT/'deployment/neon-demo/after002-schema.json'
REFERENCE_SHA256='835ea9b26a9808dacddc4a83acbd8c0262f9590bce4c9d169ea4653a0a82f131'

def verified_reference():
    raw=REFERENCE.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=REFERENCE_SHA256:
        raise RuntimeError('After002 reference hash mismatch')
    return json.loads(raw)

def check_search_security(c):
    with c.transaction():
        c.execute('SET TRANSACTION READ ONLY')
        path=c.execute("SELECT current_schema(),current_schemas(true)::text[],current_setting('search_path')").fetchone()
        if path[0]!='public' or path[2].replace(' ','')!='public,pg_temp':
            raise RuntimeError('Unexpected migration search_path')
        if path[1][:2]!=['pg_catalog','public']:
            raise RuntimeError('System lookup precedence is unsafe')
        owners=c.execute("SELECT pg_get_userbyid(d.datdba),pg_get_userbyid(n.nspowner) FROM pg_database d CROSS JOIN pg_namespace n WHERE d.datname=current_database() AND n.nspname='public'").fetchone()
        if owners[0]!='neondb_owner' or owners[1] not in ('neondb_owner','pg_database_owner'):
            raise RuntimeError('Untrusted schema ownership')
        creators=c.execute("SELECT CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END FROM pg_namespace n CROSS JOIN LATERAL aclexplode(COALESCE(n.nspacl,acldefault('n',n.nspowner))) a WHERE n.nspname='public' AND a.privilege_type='CREATE' ORDER BY 1").fetchall()
        if any(r[0] not in ('neondb_owner','pg_database_owner') for r in creators):
            raise RuntimeError('Untrusted public CREATE grant')
        if c.execute("SELECT EXISTS(SELECT 1 FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid WHERE r.rolname IN ('neondb_owner','pg_database_owner'))").fetchone()[0]:
            raise RuntimeError('Unexpected membership in application owner role')
        effective_creators=c.execute("SELECT rolname,rolsuper FROM pg_roles WHERE has_schema_privilege(oid,'public','CREATE') ORDER BY rolname").fetchall()
        if any(not is_super and role not in ('neondb_owner','pg_database_owner') for role,is_super in effective_creators):
            raise RuntimeError('Untrusted effective public CREATE privilege')
        # No temporary schema objects in this fresh, dedicated owner session.
        if c.execute('SELECT EXISTS(SELECT 1 FROM pg_class WHERE relnamespace=pg_my_temp_schema())').fetchone()[0]:
            raise RuntimeError('Temporary objects forbidden in migration session')
        if not c.execute("SELECT has_schema_privilege(current_user,'public','CREATE')").fetchone()[0]:
            raise RuntimeError('Application schema CREATE required')
        return dict(create_schema='public',system_lookup_first=True,temp_lookup_last=True,
                    explicit_create_grantees=[r[0] for r in creators],
                    effective_create_roles=[r[0] for r in effective_creators],temporary_objects=False)

def structural_snapshot(c,*,in_transaction=False):
    """All public relations/types/routines and exact table/sequence definitions.

    Column attnum includes dropped slots; definitions are deparsed under the same
    transaction-local path on both reference and candidate (no unstable OIDs).
    Owners, policies, rules, inheritance and relation flags are part of equality.
    ACLs vary by Neon provider; their effective security is checked separately.
    """
    queries={
        'relations': """SELECT c.relname,c.relkind::text,pg_get_userbyid(c.relowner),c.relpersistence::text,c.relrowsecurity,c.relforcerowsecurity,c.relreplident::text,c.reloptions,am.amname
            FROM pg_class c LEFT JOIN pg_am am ON am.oid=c.relam WHERE c.relnamespace='public'::regnamespace ORDER BY c.relname""",
        'columns': """SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attisdropped,a.attidentity::text,a.attgenerated::text,pg_get_expr(d.adbin,d.adrelid),CASE WHEN a.attcollation=0 THEN NULL ELSE a.attcollation::regcollation::text END,a.attstorage::text,a.attcompression::text,a.attstattarget
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p','v','m','f') AND a.attnum>0 ORDER BY c.relname,a.attnum""",
        'constraints': """SELECT c.conrelid::regclass::text,c.conname,c.contype::text,pg_get_constraintdef(c.oid,false),c.convalidated,c.condeferrable,c.condeferred,c.connoinherit,c.conislocal,c.coninhcount
            FROM pg_constraint c WHERE c.connamespace='public'::regnamespace ORDER BY 1,2""",
        'indexes': """SELECT t.relname,i.relname,pg_get_indexdef(x.indexrelid,0,false),x.indisunique,x.indisprimary,x.indisexclusion,x.indimmediate,x.indisclustered,x.indisvalid,x.indisready,x.indislive,x.indisreplident,x.indnullsnotdistinct
            FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid JOIN pg_class t ON t.oid=x.indrelid WHERE i.relnamespace='public'::regnamespace ORDER BY 1,2""",
        'sequences': """SELECT c.relname,format_type(s.seqtypid,NULL),s.seqstart,s.seqincrement,s.seqmax,s.seqmin,s.seqcache,s.seqcycle,t.relname,a.attname,d.deptype::text
            FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid LEFT JOIN pg_depend d ON d.classid='pg_class'::regclass AND d.objid=c.oid AND d.refclassid='pg_class'::regclass AND d.deptype IN ('a','i') LEFT JOIN pg_class t ON t.oid=d.refobjid LEFT JOIN pg_attribute a ON a.attrelid=d.refobjid AND a.attnum=d.refobjsubid
            WHERE c.relnamespace='public'::regnamespace ORDER BY c.relname""",
        'triggers': """SELECT c.relname,t.tgname,pg_get_triggerdef(t.oid,false),t.tgenabled::text FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid WHERE NOT t.tgisinternal AND c.relnamespace='public'::regnamespace ORDER BY 1,2""",
        'internal_triggers': """SELECT c.relname,k.conname,t.tgfoid::regprocedure::text,t.tgtype,t.tgenabled::text,t.tgdeferrable,t.tginitdeferred,encode(t.tgargs,'hex') FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_constraint k ON k.oid=t.tgconstraint WHERE t.tgisinternal AND c.relnamespace='public'::regnamespace ORDER BY 1,2,3,4""",
        'routines': """SELECT p.proname,pg_get_function_identity_arguments(p.oid),pg_get_userbyid(p.proowner),p.prokind::text,p.prosecdef,p.proconfig,p.prosrc FROM pg_proc p WHERE p.pronamespace='public'::regnamespace ORDER BY 1,2""",
        'types': """SELECT t.typname,t.typtype::text,pg_get_userbyid(t.typowner),t.typnotnull,t.typdefault FROM pg_type t WHERE t.typnamespace='public'::regnamespace ORDER BY t.typname""",
        'rules': """SELECT c.relname,r.rulename,pg_get_ruledef(r.oid,false) FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class WHERE c.relnamespace='public'::regnamespace ORDER BY 1,2""",
        'policies': """SELECT tablename,policyname,permissive,roles::text,cmd,qual,with_check FROM pg_policies WHERE schemaname='public' ORDER BY 1,2""",
        'inheritance': """SELECT inhrelid::regclass::text,inhparent::regclass::text,inhseqno FROM pg_inherits WHERE inhrelid IN (SELECT oid FROM pg_class WHERE relnamespace='public'::regnamespace) ORDER BY 1,2""",
    }
    with nullcontext() if in_transaction else c.transaction():
        if not in_transaction:
            c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        c.execute('SET LOCAL search_path=public,pg_temp')
        return {key:[list(row) for row in c.execute(query).fetchall()] for key,query in queries.items()}

def check_after002(c):
    reference=verified_reference()
    with c.transaction():
        c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        actual=structural_snapshot(c,in_transaction=True)
        if actual!=reference:
            differences=sorted(key for key in reference if actual.get(key)!=reference[key])
            raise RuntimeError('After002 structural mismatch: '+','.join(differences))
        if c.execute("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='render_app')").fetchone()[0]:
            raise RuntimeError('After002 runtime role must be absent')
        residual=c.execute("""SELECT EXISTS(SELECT 1 FROM pg_proc WHERE proname IN ('ai_transaction_version','ai_audit_immutable')) OR EXISTS(SELECT 1 FROM pg_class WHERE relname IN ('ai_pending_actions','ai_action_audit_log','uq_ai_audit_confirmed','ix_ai_actions_owner_status_created','ix_ai_audit_action_time')) OR EXISTS(SELECT 1 FROM pg_trigger WHERE NOT tgisinternal AND tgname IN ('ai_transaction_version_before_update','ai_audit_no_update_delete','ai_audit_no_truncate'))""").fetchone()[0]
        if residual: raise RuntimeError('Residual 003 objects forbidden')
        counts={table:c.execute('SELECT count(*) FROM public.'+table).fetchone()[0] for table in ('users','categories','transactions')}
        if any(counts.values()): raise RuntimeError('After002 application tables must be empty')
        for sequence in ('users_id_seq','categories_id_seq','transactions_id_seq'):
            if c.execute('SELECT last_value,is_called FROM public.'+sequence).fetchone()!=(1,False):
                raise RuntimeError('After002 sequence state mismatch')
    return dict(exact_structure=True,reference_sha256=REFERENCE_SHA256,row_counts=counts,
                residual_003=False,user_triggers=False,runtime_role_exists=False,sequences_unused=True)
