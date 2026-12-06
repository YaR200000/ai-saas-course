"""Read-only stage validation and narrow runtime ACL verification."""
from decimal import Decimal

TABLES=('users','categories','transactions','ai_pending_actions','ai_action_audit_log')

def snapshot(c):
    with c.transaction():
        c.execute('SET TRANSACTION READ ONLY')
        tables=[r[0] for r in c.execute("SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind IN ('r','p') ORDER BY relname").fetchall()]
        columns={t:[r[0] for r in c.execute("SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped ORDER BY attnum",('public.'+t,)).fetchall()] for t in tables}
        constraints=[dict(table=r[0],name=r[1],kind=r[2],validated=r[3]) for r in c.execute("SELECT conrelid::regclass::text,conname,contype,convalidated FROM pg_constraint WHERE connamespace='public'::regnamespace ORDER BY conrelid,conname").fetchall()]
        indexes=[dict(table=r[0],name=r[1],valid=r[2],unique=r[3],predicate=r[4]) for r in c.execute("SELECT i.indrelid::regclass::text,ic.relname,i.indisvalid,i.indisunique,pg_get_expr(i.indpred,i.indrelid) FROM pg_index i JOIN pg_class ic ON ic.oid=i.indexrelid WHERE ic.relnamespace='public'::regnamespace ORDER BY ic.relname").fetchall()]
        triggers=[dict(table=r[0],name=r[1],enabled=r[2]) for r in c.execute("SELECT tgrelid::regclass::text,tgname,tgenabled::text FROM pg_trigger WHERE NOT tgisinternal AND tgrelid IN (SELECT oid FROM pg_class WHERE relnamespace='public'::regnamespace) ORDER BY tgname").fetchall()]
        return dict(tables=tables,columns=columns,constraints=constraints,indexes=indexes,triggers=triggers,
                    counts=dict(tables=len(tables),constraints=len(constraints),indexes=len(indexes),triggers=len(triggers)))

def check_stage(c,stage):
    s=snapshot(c)
    final=stage=='003'
    assert set(s['tables'])==set(TABLES if final else TABLES[:3]),'Unexpected table set'
    assert all(r['validated'] for r in s['constraints']),'Unvalidated constraint'
    assert all(r['valid'] for r in s['indexes']),'Invalid index'
    base={'id','user_id','category_id','amount','description','created_at'}
    if stage in ('001','002','003'): base|={'telegram_chat_id','telegram_message_id'}
    if stage in ('002','003'): base|={'type','date'}
    if final: base|={'version'}
    assert set(s['columns']['transactions'])==base,'Unexpected transaction columns'
    required={'ck_transactions_amount_positive'}
    if stage in ('001','002','003'): required|={'uq_categories_name','uq_transactions_telegram_message','ck_transactions_message_pair'}
    if stage in ('002','003'): required|={'ck_transactions_type'}
    if final: required|={'ck_transactions_version','uq_ai_action_intent'}
    assert required<={r['name'] for r in s['constraints']},'Missing stage constraint'
    if final:
        with c.transaction():
            c.execute('SET TRANSACTION READ ONLY')
            functions=c.execute("SELECT proname,prosecdef,pg_get_userbyid(proowner) FROM pg_proc WHERE pronamespace='public'::regnamespace ORDER BY proname").fetchall()
            assert functions==[('ai_audit_immutable',False,'neondb_owner'),('ai_transaction_version',False,'neondb_owner')],'Unexpected function schema/ownership/security mode'
        assert {r['name'] for r in s['triggers']}=={'ai_transaction_version_before_update','ai_audit_no_update_delete','ai_audit_no_truncate'}
        assert all(r['enabled']=='O' for r in s['triggers'])
        assert any(r['name']=='uq_ai_audit_confirmed' and r['unique'] and r['predicate'] for r in s['indexes'])
    else: assert not s['triggers']
    return s

def check_seed(c):
    with c.transaction():
        c.execute('SET TRANSACTION READ ONLY')
        users=c.execute('SELECT id FROM public.users').fetchall()
        assert len(users)==1,'Unexpected demo users'
        uid=users[0][0]
        counts=c.execute('SELECT (SELECT count(*) FROM public.categories),(SELECT count(*) FROM public.transactions),(SELECT count(*) FROM public.ai_pending_actions),(SELECT count(*) FROM public.ai_action_audit_log)').fetchone()
        assert tuple(counts)==(3,3,0,0),'Unexpected demo row counts'
        income,expense=c.execute("SELECT COALESCE(sum(amount) FILTER(WHERE type='income'),0),COALESCE(sum(amount) FILTER(WHERE type='expense'),0) FROM public.transactions WHERE user_id=%s",(uid,)).fetchone()
        assert income==Decimal('1200.00') and expense==Decimal('283.40')
        assert c.execute('SELECT count(*) FROM public.transactions WHERE user_id<>%s',(uid,)).fetchone()[0]==0
        return dict(users=1,categories=3,transactions=3,pending_actions=0,audit_events=0,
                    income=str(income),expense=str(expense),balance=str(income-expense),api_allowed_user_id=uid)

def check_runtime(c,*,login=False):
    role='render_app'
    with c.transaction():
        c.execute('SET TRANSACTION READ ONLY')
        flags=c.execute('SELECT rolcanlogin,rolinherit,rolsuper,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls FROM pg_roles WHERE rolname=%s',(role,)).fetchone()
        assert flags==(login,False,False,False,False,False,False),'Unexpected runtime role flags'
        memberships=c.execute('SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid WHERE member=(SELECT oid FROM pg_roles WHERE rolname=%s)',(role,)).fetchall()
        assert not memberships,'Runtime role membership forbidden'
        assert c.execute("SELECT has_database_privilege(%s,current_database(),'CONNECT'),has_database_privilege(%s,current_database(),'CREATE'),has_database_privilege(%s,current_database(),'TEMPORARY'),has_schema_privilege(%s,'public','USAGE'),has_schema_privilege(%s,'public','CREATE')",(role,)*5).fetchone()==(True,False,False,True,False)
        allow={'SELECT':{'users':{'id'},'ai_action_audit_log':{'occurred_at'}},
               'INSERT':{'users':set(),'categories':{'name'},'transactions':{'user_id','category_id','amount','description','type','date','telegram_chat_id','telegram_message_id'}},
               'UPDATE':{'users':{'created_at'},'transactions':{'category_id'},'ai_pending_actions':{'status','resolved_at','error_code','result_transaction_id','result_snapshot'},'categories':set(),'ai_action_audit_log':set()},
               'REFERENCES':{}}
        checked=0
        for table in TABLES:
            assert c.execute('SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid=to_regclass(%s)',('public.'+table,)).fetchone()[0]=='neondb_owner'
            columns=[r[0] for r in c.execute('SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped',('public.'+table,)).fetchall()]
            for privilege in allow:
                default=set(columns) if (privilege=='SELECT' and table in ('categories','transactions','ai_pending_actions')) or (privilege=='INSERT' and table in ('ai_pending_actions','ai_action_audit_log')) else set()
                expected=allow[privilege].get(table,default)
                for column in columns:
                    actual=c.execute('SELECT has_column_privilege(%s,%s,%s,%s)',(role,'public.'+table,column,privilege)).fetchone()[0]
                    assert actual==(column in expected),'Unexpected effective column privilege'
                    checked+=1
            for privilege in ('DELETE','TRUNCATE','TRIGGER','MAINTAIN'):
                actual=c.execute('SELECT has_table_privilege(%s,%s,%s)',(role,'public.'+table,privilege)).fetchone()[0]
                assert actual==(privilege=='DELETE' and table=='transactions'),'Unexpected table privilege'
        for sequence in ('users_id_seq','categories_id_seq','transactions_id_seq'):
            for privilege in ('USAGE','SELECT','UPDATE'):
                actual=c.execute('SELECT has_sequence_privilege(%s,%s,%s)',(role,'public.'+sequence,privilege)).fetchone()[0]
                assert actual==(privilege=='USAGE' and sequence!='users_id_seq'),'Unexpected sequence privilege'
        for name in ('ai_transaction_version','ai_audit_immutable'):
            assert c.execute('SELECT has_function_privilege(%s,%s,\'EXECUTE\')',(role,'public.'+name+'()')).fetchone()[0]
            assert not c.execute("SELECT EXISTS(SELECT 1 FROM pg_proc p CROSS JOIN LATERAL aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) a WHERE p.oid=to_regprocedure(%s) AND a.grantee=0 AND a.privilege_type='EXECUTE')",('public.'+name+'()',)).fetchone()[0]
            assert c.execute('SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid=to_regprocedure(%s)',('public.'+name+'()',)).fetchone()[0]=='neondb_owner'
        assert not c.execute("SELECT EXISTS(SELECT 1 FROM pg_class r CROSS JOIN LATERAL aclexplode(r.relacl) a WHERE r.relnamespace='public'::regnamespace AND a.grantee=(SELECT oid FROM pg_roles WHERE rolname=%s) AND a.is_grantable)",(role,)).fetchone()[0]
        assert not c.execute("SELECT EXISTS(SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace AND relowner=(SELECT oid FROM pg_roles WHERE rolname=%s)) OR EXISTS(SELECT 1 FROM pg_proc WHERE pronamespace='public'::regnamespace AND proowner=(SELECT oid FROM pg_roles WHERE rolname=%s)) OR EXISTS(SELECT 1 FROM pg_type WHERE typnamespace='public'::regnamespace AND typowner=(SELECT oid FROM pg_roles WHERE rolname=%s))",(role,)*3).fetchone()[0],'Runtime owns application objects'
        return dict(login=login,inherit=False,admin_flags=False,memberships=[],effective_acl_verified=True,
                    column_privileges_checked=checked,ownership='neondb_owner',
                    known_limitation='UPDATE(users.created_at) required for current row locking')
