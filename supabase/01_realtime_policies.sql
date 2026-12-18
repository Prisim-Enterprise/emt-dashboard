-- Run once in the Supabase SQL editor (project emt-dashboard). Idempotent.
--
-- Live updates use Supabase Realtime Broadcast on PRIVATE channels. Our API signs a short-lived token (5 minutes) after our own
-- login; the token carries the list of channels that user may join in a `topics` claim. This policy lets a client receive on a
-- channel only if the channel is in that list. There is deliberately NO insert policy: browsers and apps can never send; only
-- the API publishes, with the secret key, from the server.
--
-- Also needed in the dashboard (Realtime > Settings): turn OFF "Allow public access", so the publishable key alone cannot
-- join any channel. And Settings > JWT Keys: our ES256 signing key imported and set as current.

drop policy if exists "spike receive" on realtime.messages;
drop policy if exists "spike send" on realtime.messages;
drop policy if exists "emt receive own channels" on realtime.messages;

create policy "emt receive own channels"
on realtime.messages
for select
to authenticated
using (
  realtime.messages.extension in ('broadcast')
  and exists (
    select 1
    from jsonb_array_elements_text(
      coalesce((current_setting('request.jwt.claims', true))::jsonb -> 'topics', '[]'::jsonb)
    ) as t(topic)
    where t.topic = (select realtime.topic())
  )
);
