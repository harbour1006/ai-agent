BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL timezone='UTC';
DO $$
BEGIN
 IF (SELECT count(*) FROM pg_tables WHERE schemaname='public')<>41
 OR (SELECT version_num FROM alembic_version) IS DISTINCT FROM '0015'
 OR EXISTS (SELECT 1 FROM customers c LEFT JOIN customer_balances b ON c.id=b.customer_id
   WHERE b.customer_id IS NULL OR b.balance_micro<>COALESCE((SELECT sum(amount_micro)
     FROM ledger_entries WHERE customer_id=c.id),0) OR b.reserved_micro<>COALESCE(
     (SELECT sum(amount_micro) FROM balance_holds WHERE customer_id=c.id AND status='held'),0))
 OR (SELECT count(DISTINCT relname) FROM pg_trigger t JOIN pg_class c ON t.tgrelid=c.oid
     WHERE t.tgenabled='O' AND c.relnamespace='public'::regnamespace
     AND relname IN ('ledger_entries','payment_callbacks','audit_events','model_price_versions')
     AND pg_get_triggerdef(t.oid) LIKE '%append_only%')<>4
 THEN RAISE EXCEPTION 'inventory mismatch'; END IF;
END $$;
SELECT format('SELECT %L, count(*),encode(sha256(convert_to(coalesce(string_agg(rowval, '''' ORDER BY rowval COLLATE "C"),''''),''UTF8'')),''hex'') FROM (SELECT to_jsonb(t)::text rowval FROM public.%I t) q',tablename,tablename)
 FROM pg_tables WHERE schemaname='public' ORDER BY tablename COLLATE "C"
\gexec
SELECT c.relname,t.tgenabled,pg_get_triggerdef(t.oid),pg_get_functiondef(t.tgfoid)
 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
 WHERE NOT t.tgisinternal AND c.relnamespace='public'::regnamespace ORDER BY 1,3;
COMMIT;
