Brazilian finance automation
============================

This repo carries Brazilian bank transactions into YNAB. A scheduled GitHub
Action runs `financas_automatizadas/main.py` once a day, which pulls a
trailing window of transactions from Pluggy and posts them to the YNAB API.

Setup instructions live in `README.md`. This file covers how the pieces relate
and how to debug them, which is the part that is not obvious from the code.

The chain, and where it breaks
------------------------------

```
your banks  ->  MyPluggy  ->  an Item in your Pluggy Application  ->  this Action  ->  YNAB
               (consumer)      (developer dashboard)
```

**MyPluggy and the developer Dashboard are two different systems**, and
conflating them will cost you an afternoon:

- **MyPluggy** (<https://meu.pluggy.ai>) is the consumer app where you connect
  your banks. Your transactions live here.
- **The developer Dashboard** (<https://dashboard.pluggy.ai>) holds the
  *Application* that owns the `PLUGGY_CLIENT_ID` and `PLUGGY_CLIENT_SECRET` this
  Action authenticates with. **This is the only thing the Action can see.**

The bridge between them is a MeuPluggy OAuth authorization performed from inside
the Application, **once per connected bank**. Bank connections can be perfectly
healthy and up to date in MyPluggy while the Application has no access to them
at all — so "MyPluggy looks fine" is not evidence the sync works.

**An Item is one bank connection, not one account.** One Item can hold several
accounts: a Nubank Item covers both the checking account and the credit card.
Two Items serving three configured accounts is normal, not a symptom.

Each account is configured by an `ACCOUNT_<n>_PLUGGY_ID` repository secret
holding that account's Pluggy account id.

Two things that lie to you
--------------------------

Both of these hid a ten-week outage (2026-07-10 to 2026-09-19) in which no
transaction reached YNAB and nothing anywhere reported a problem.

**1. A successful Action run does not mean transactions were imported.** Asking
Pluggy for transactions belonging to an account id it cannot resolve, for
whatever reason, returns an empty list and HTTP 200, which is indistinguishable
from a quiet week. A run that checks nothing more exits zero and goes green.

In that outage the ids themselves were fine: a bug at Pluggy stopped them
resolving, and once Pluggy fixed it the same ids worked again. So an id that
stops resolving is not proof it is dead. Reconnecting a bank mints new account
ids and voids `import_id` duplicate protection (see the duplicates section),
which is a real cost paid for nothing when the fault is Pluggy's.

The sync now checks the health of the connection itself and exits non-zero when
an account id no longer resolves, so a green run means more than it used to —
but only for runs that carried that check. **Read the log, not the conclusion:**
a checked run prints a per-account `Connection:` line. A green run without that
line ran older code and proves nothing.

**2. A Pluggy Item reports itself healthy while holding nothing.** An Item can
return `status: UPDATED`, `executionStatus: SUCCESS` and `error: None` while
containing zero accounts and serving no data. Those fields describe how the last
execution went, not whether the data is current, so they are not evidence that
anything is flowing.

Two fields that *are* worth trusting, and the sync now fails on both:

- **`lastUpdatedAt` does track data collection.** Through the outage both Items
  sat frozen at timestamps months old; since it was fixed, both advance daily. A
  frozen `lastUpdatedAt` is the earliest available signal that data has stopped
  arriving, and would have caught the outage within days rather than ten weeks.
- **`error`** being populated means Pluggy itself is reporting a fault, which
  needs no interpretation.

The question that discriminates hardest, though: **can the configured account ids
still be fetched?** A 404 there proves the sync cannot get that account's data,
so it is broken now. It does not prove the id is dead.

Two consents, one visible
-------------------------

Every Item in the Application is a **MeuPluggy** Item, and two separate
authorizations stand behind it:

- **The Meu Pluggy authorization** — the grant made from the Application to
  your Meu Pluggy account. It lasts **one year** and is exposed on the Item as
  `consentExpiresAt`. It is the one the sync checks, warning 14 days ahead and
  failing once it has passed; each synced account's `Connection:` line logs it.
  ([Meu Pluggy guide](https://docs.pluggy.ai/en/docs/guides/meu-pluggy-personal-use))
- **The bank's Open Finance consent**, held by the bank connection *inside*
  Meu Pluggy. **The Application cannot see it**, so nothing here checks it.
  If a bank inside Meu Pluggy stops collecting, the first sign is the 2-day
  staleness check, not a consent warning.

So when Pluggy support says "`consentExpiresAt` is empty" or quotes a different
id (as on 2026-10-18 — their `2531c74f…` against our `775505d2…`), check which
layer they mean before concluding the sync is blind. That reply referred to
the bank connection; the Application's Items carried
`2027-03-20T06:48:42.770Z` all along, the same date support gave for the
Meu Pluggy authorization.

On the Application's Items, a null `consentExpiresAt` fails the run with a
warning rather than passing: the only null seen so far was on Items that had
stopped serving data (2026-09-19). An expired authorization looks like this:
reads come back empty while the Item still shows `UPDATED` with no error, until
the next update moves it to `LOGIN_ERROR` / `USER_AUTHORIZATION_EXPIRED`.

**Renewing the authorization takes Kevin; no API call can renew it.** He repeats
the connect flow in the dashboard with the MeuPluggy connector. The guide warns
not to assume the data stays on the same Item afterwards: if it has moved to a
new Item, whether or not the old account ids still resolve, `import_id`
duplicate protection is gone, and the `ACCOUNT_<n>_PLUGGY_ID` secrets are
updated only by the procedure in the duplicates section.

Diagnosing
----------

Start with what the runs actually printed, not whether they passed:

```
gh run list -R mieubrisse/brazilian-finance-automation --workflow sync-to-ynab.yml --limit 10
gh run view <run-id> -R mieubrisse/brazilian-finance-automation --log
```

Then ask what the credentials can see:

```
gh workflow run diagnose-pluggy.yml -R mieubrisse/brazilian-finance-automation
```

That looks up the Item behind each configured account and reports, per Item,
whether these credentials can see it, its status and timestamps, and every
account under it. Ids are printed abbreviated (first 8 and last 4 characters)
and balances not at all, because this repository is public and its Action logs
are world-readable.

**Never give a full Item id as a dispatch input, and do not add an input that
takes one.** A dispatch input cannot be hidden. GitHub hands it to the runner in
clear text, and a run re-run with debug logging publishes it in the run's
downloadable log archive, whatever the job masks. `gh run view --log` does not
show that file, so a clean-looking log proves nothing. The workflow declares no
input for this reason: GitHub refuses `-f item_ids=…` with HTTP 422 and creates
no run.

An Item no configured account leads to is not found this way. The usual case is
a bank just reconnected: the configured account id no longer resolves, and
Pluggy deliberately exposes **no endpoint that lists Items**. Read the Item id
off the Items list of your Application in the dashboard and put it in a
repository secret, comma-separated for several. Only a secret will do: an
Actions variable is printed in the log unmasked.

```
gh secret set DIAGNOSE_ITEM_IDS -R mieubrisse/brazilian-finance-automation
```

That prompts for the value. While the secret is set, a run diagnoses exactly
those Items and not the configured ones, so delete it afterwards:

```
gh secret delete DIAGNOSE_ITEM_IDS -R mieubrisse/brazilian-finance-automation
```

Backfilling a gap
-----------------

The sync only ever asks for a trailing window, 14 days by default
(`DEFAULT_LOOKBACK_DAYS` in `my_pluggy.py`). Anything that fell outside that
window while the pipeline was broken **will never arrive on its own**. Fixing
the pipeline fixes the future, not the gap.

To backfill, dispatch the normal sync with a wider lookback:

```
gh workflow run sync-to-ynab.yml \
  -R mieubrisse/brazilian-finance-automation \
  --ref kevin-main \
  -f lookback_days=<days>
```

A blank input means the 14-day default, which is what scheduled runs use.
Kevin set that number on 2026-12-23 (Linear KEV-1805): Pluggy can store a day a
week or more after its date, and under the earlier 6-day default a day
re-collected in October 2026 arrived after the window had passed it and never
reached YNAB.

**A wide window spends no Open Finance allowance and may be repeated.** The sync
never creates or updates an Item. It only reads what Pluggy has already stored:
one `POST /auth`, and otherwise `GET`s. Pluggy support confirmed this on
2026-10-23: "Consultar GET /transactions na nossa API retorna o que já está
armazenado e não consome essa cota."

Open Finance does ration fetching, but what it rations is Pluggy fetching from
the bank ([rate limits](https://docs.pluggy.ai/docs/rate-limits-of)). Per CPF,
institution and product, Pluggy may fetch transactions 240 times a month
reaching 1–6 days back, and 4 times a month reaching 7–365 days back.
Past that the Item shows `PARTIAL_SUCCESS` and the product gets nothing new
until the 1st of the next month. The one client call that page counts against a
limit is the real-time balance, `GET /accounts/{id}/balance`, and nothing here
calls it.

**That limit is why a gap can outlive the pipeline's repair.** Pluggy support
said in the same message that their routine collection reaches back only about
7 days, while the rate-limit page says the 7–365-day fetch runs at "Item
creation and every 7 days". Which holds in practice has not been observed. So
days a connection stayed frozen for longer than a week may not be in Pluggy's
store yet, and no window finds a day that is not there. Such a day may still
turn up within about a week, and the scheduled runs then import it by
themselves while it is no more than 14 days old. Ask Pluggy for any that does
not turn up, and run the wide window for a day that came in older than that.

How wide to make the window depends on whether a bank was reconnected since the
gap began:

- **Never reconnected:** wide enough to cover the gap comfortably. `import_id`
  makes the overlap harmless.
- **Reconnected:** check that `ACCOUNT_<n>_IMPORT_SINCE` was set for this
  reconnect, for each of the bank's accounts, as "Duplicates, and when
  protection disappears" below describes. A date left from an earlier reconnect
  protects nothing. Nothing dated before it is sent, however wide the window.
  So a gap from before that date cannot be backfilled; enter it by hand from
  the bank. Without a current date, everything in the window that the budget
  already holds is duplicated.

Two things do bound a window, the daily one included. `get_transactions` reads
one page of 500 transactions per account, and fails that account's sync if the
window holds more. And the sync makes one YNAB request per transaction it
sends, repeats included, while YNAB allows an access token 200 requests in any
hour ([YNAB API](https://api.ynab.com/), "Rate Limiting"). A window sending
more than that across all accounts fails partway with HTTP 429, and repeating
the run does not finish it, because every run re-sends the window from its
start.

Nubank's interest
-----------------

Nubank pays interest on the checking balance, and Pluggy sends no transaction
for it (a year of transactions, asked on 2026-12-22, held none; Itaú's feed does
carry its interest). The balance Pluggy reports does include it. So
`interest.py` works it out: in the first days of a month, once Pluggy has read
the bank after the month closed, it enters the bank balance minus YNAB's cleared
balance as one transaction dated the month's last day, with the import id
`rendimento:<YYYY-MM>`.

- **It is switched on per account** by `ACCOUNT_<n>_INTEREST_SINCE` in
  `sync-to-ynab.yml`, the first month to enter. Leave it off an account whose
  feed carries interest.
- **A difference that cannot be interest fails the run and enters nothing**:
  the bank holding less than YNAB, or more by over 2% of the highest overnight
  balance the month held. Look for a transaction that is missing, duplicated,
  changed or uncleared in YNAB before raising the limit.
- **That failure stops by itself after about five days, fixed or not.** The
  month is then left out, and the next month's comparison covers both. It may be
  refused in turn, since two months' interest is held to one month's limit.
- **A small deposit that never reached YNAB is taken for interest**, since only
  the size tells them apart. Compare an odd-looking entry with the statement.
- **Never print the amounts**, in a log line, an error or a fixture: this
  repository and its logs are public.

Duplicates, and when protection disappears
------------------------------------------

Re-sending the same window every day is safe because each transaction is posted
with its Pluggy transaction id as YNAB's `import_id`, and YNAB answers a repeat
with `409 Conflict` rather than creating it. The sync treats 409 as
"already imported" and counts it separately from genuinely new transactions.

**That protection is tied to the Pluggy connection.** A remade connection
re-issues every transaction under a new id, so after reconnecting, re-importing
dates already present in YNAB will genuinely duplicate them. The first
scheduled run with the new account id would do exactly that to its whole
14-day window. `lookback_days` cannot prevent it: it narrows one dispatched run,
and the next morning's scheduled run uses the default again.

What bounds it is `ACCOUNT_<n>_IMPORT_SINCE`, an optional repository variable
per account holding a day written `YYYY-MM-DD`. Nothing dated before that day
is sent to YNAB, by scheduled runs and backfills alike. A value that cannot be
read, or that lies more than a day in the future, stops the run before anything
is sent. So after a genuine reconnect the order is as follows, with steps 2 to 4
done in one sitting and no sync in between (the scheduled one is at 06:00 UTC):

1. Reconnect the bank in the dashboard.
2. For each account of that connection, set the variable to the day after the
   account's last transaction already in YNAB. One connection can hold several
   accounts, and each has its own last transaction. Check the year: a date a
   year back is accepted and bounds nothing. If any account's last transaction is
   dated today in São Paulo, set nothing yet and start this step again tomorrow,
   or whatever else happens today is left out for good.
3. Compare each account with the bank up to that last day, by date and amount
   rather than by `import_id`, and enter by hand, as cleared, any transaction
   YNAB lacks. The date leaves it out for good.
4. Straight afterwards, update the `ACCOUNT_<n>_PLUGGY_ID` secrets.
5. If any of the dates is 14 or more days back, make the next sync one you
   dispatch by hand, before the next scheduled run, with a window a few days
   wider than the oldest of them needs ("Backfilling a gap"). The default window
   would not fetch the days in between, and the dates keep the extra width
   harmless. If step 3 had you enter anything dated yesterday, dispatch it only
   once Pluggy has collected again, normally by 22:00 in São Paulo. If no date is
   that old, dispatch nothing: the next scheduled run is the first.

```
gh variable set ACCOUNT_<n>_IMPORT_SINCE -R mieubrisse/brazilian-finance-automation --body <YYYY-MM-DD>
```

An old id that still works, as it can when an authorization is renewed before
it expires, keeps importing new days until the secret changes, and the new id
then sends those days again. So if a sync did run between steps 2 and 4, repeat
steps 2 and 3. If its log also says `Interest: <month> entered`, that entry may
hold a transaction step 3 now has you enter, so change its amount in YNAB to the
interest the bank's statement shows for that month. Only an old id that already
returns 404 sends nothing in the meantime. The variable may stay set afterwards,
but every later reconnect needs a new date: the old one bounds nothing.

Steps 3 and 5 cannot be left for after the next sync. On an account with
interest switched on, that sync may be the one that compares the closed month,
and it enters a missing deposit as interest without failing; the deposit then
counts twice once it does arrive (see "Nubank's interest"). A run dispatched just to check the
new id can do harm the same way: the balance Pluggy holds may be older than a
transaction you entered in step 3. Allow a day's difference in the
comparison: a transaction made from 21:00 on in São Paulo and imported
before 2026-12-23 kept its UTC day, so it sits one day later in YNAB than the
sync dates it now (Linear KEV-1942).

Deleting a transaction in YNAB is irreversible — there is no undelete, and
recreating it severs its link to the imported bank record permanently. Diagnose
duplicates; do not delete your way out of them.

Gotchas
-------

- The default branch is `kevin-main`, not `main`. There is no `main` branch;
  anything pinned to it gets a 404.
- `make test` runs the suite, and the `Test` workflow runs it on every pull
  request against `kevin-main`. Every test runs under a strict `requests_mock`
  (`tests/conftest.py`), so a test that would reach real Pluggy or YNAB fails
  instead. CI also runs `make test-offline`, which repeats the suite with no
  network at all. The repo is public: fixtures stay synthetic, never ids or
  transactions copied from a run log.
- The workflows pin each action to a commit, since a tag can be moved to other
  code, and `.github/install-uv.sh` installs one exact uv checked against its
  hash. Nothing proposes updates: raise a pin when a run warns or fails over
  one, or an advisory names it. `git ls-remote --tags
  https://github.com/<owner>/<action>` gives the commits; where a tag has a
  second line ending in `^{}`, that line's is the one to use.
- The repository's Actions settings allow GitHub's own actions, those in
  Kevin's own repositories, and any other only when they list it, by exact
  pattern. A run that uses one they refuse fails at startup with no job and no
  log; only its web page says why. The daily sync would then stop.

For the repo owner
------------------

Kevin's own routing, conventions, and escalation context for this pipeline live
in his private Claude skill `/brazilian-finance-automation`, alongside `/ynab`
for what happens to the transactions after they land. Invoke those when working
on this repo from one of his machines; everything needed to work on the code
itself is in this file and the README.
