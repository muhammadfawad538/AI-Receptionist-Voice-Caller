# Learning log — concepts to revisit

Questions asked at each module's Step B that we deferred instead of answering
in full at the time. Short answers are given here so the record exists; come
back and work through the reasoning yourself when you have time, then you can
delete the "answer" and re-derive it to check yourself.

## M1 — Backend & DB

1. **Why `SET LOCAL`, not `SET`, for the tenant context — given we use a connection pool?**
   Answer: a connection pool reuses the same physical Postgres connection across many different requests over its lifetime. `SET` changes the setting for the rest of that connection's life — so request B, reusing a connection request A used, would inherit request A's tenant unless something reset it. `SET LOCAL` ties the setting to the current transaction only; it's automatically cleared when the transaction commits or rolls back, before the connection goes back in the pool.

2. **A background job queries `jobs` without ever setting `app.current_tenant` — what happens, and why is that the safe direction?**
   Answer: `current_setting('app.current_tenant')` with no value set raises an error (or, if coded with a default, resolves to something no real tenant_id will ever match) — either way the policy returns zero rows rather than every tenant's rows. Failing closed (see nothing) is safe; failing open (see everything) is the breach. We'll write a test asserting exactly this: an unscoped session gets 0 rows, never all rows.

3. **Does a shared `global_equipment_catalog` (not owned by any tenant) need `tenant_id` + RLS?**
   Answer: no — RLS/tenant_id is for data that belongs to exactly one tenant. A shared reference table has no owner to isolate from anyone, so forcing a `tenant_id` on it would be the wrong model (whose ID would you even put there?). The deciding question for any new table: "does this row belong to one tenant, or is it shared reference data everyone reads?" — the former gets `tenant_id` + RLS, the latter doesn't.

---
*(Append the next module's deferred questions below as they come up.)*
