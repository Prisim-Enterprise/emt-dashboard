-- Removes what the Phase 0 spike created. Safe to run more than once. Then run the checks at the bottom.
drop policy if exists "spike receive" on realtime.messages;
drop policy if exists "spike send" on realtime.messages;
drop table if exists public.spike_ticks;
select cron.unschedule(jobid) from cron.job where jobname like 'spike-%';
delete from cron.job_run_details where command like '%spike_ticks%' or command like '%example.com%';
delete from net._http_response where created < now() - interval '0 seconds' and content::text like '%Example Domain%';

-- Checks: every one of these should return no rows.
select policyname from pg_policies where schemaname = 'realtime' and policyname like 'spike%';
select to_regclass('public.spike_ticks') as spike_table_left where to_regclass('public.spike_ticks') is not null;
select jobname from cron.job where jobname like 'spike-%';
