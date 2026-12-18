-- Run in the Supabase SQL editor after the API is deployed. Schedules the escalation pass every 5 seconds.
--
-- 1. Store the two secrets in Vault (type the real values in the editor yourself; never put them in a file or in chat).
--    Run each line once, with your value:
--        select vault.create_secret('<EMT_ESCALATION_SECRET value>', 'emt_escalation_secret');
--        select vault.create_secret('<Vercel protection-bypass secret>', 'emt_vercel_bypass');   -- only while the API is on a *.vercel.app address
--    To change one later: select vault.update_secret((select id from vault.secrets where name = 'emt_escalation_secret'), '<new value>');
--
-- 2. Replace <API-ADDRESS> below with the API's https address (no trailing slash), then run the rest.

create extension if not exists pg_cron;
create extension if not exists pg_net;

select cron.unschedule('emt-escalation') where exists (select 1 from cron.job where jobname = 'emt-escalation');
select cron.schedule(
  'emt-escalation',
  '5 seconds',
  $$
  select net.http_post(
    url := '<API-ADDRESS>/api/internal/escalate',
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'X-Escalation-Secret', (select decrypted_secret from vault.decrypted_secrets where name = 'emt_escalation_secret'),
      'x-vercel-protection-bypass', coalesce((select decrypted_secret from vault.decrypted_secrets where name = 'emt_vercel_bypass'), '')
    ),
    body := '{}'::jsonb,
    timeout_milliseconds := 4000
  );
  $$
);

-- Housekeeping: the run history is never cleaned up automatically (a run every 5 seconds is 17,000 rows a day).
select cron.unschedule('emt-cron-cleanup') where exists (select 1 from cron.job where jobname = 'emt-cron-cleanup');
select cron.schedule(
  'emt-cron-cleanup',
  '17 * * * *',
  $$ delete from cron.job_run_details where end_time < now() - interval '1 day' $$
);
