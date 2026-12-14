# Transactions and consistency

A transaction is where a design's promises are kept or broken. This page explains what
{{ project_name }} promises about consistency, how its unit of work keeps those promises,
and which choices were made along the way. It is explanation: for the steps, see the
[unit of work chapter](../tutorial/unit-of-work.md) and the [how-to
guides](../how-to/handle-concurrency.md).

## The aggregate is the consistency boundary

The rules *inside* an aggregate are true **all the time**: an order never has two lines
for one product, because the order checks it. That immediate consistency is possible
because everything the rule needs lives in one place and is changed as one unit.

Rules that span **several** aggregates cannot be that strict without making every
transaction huge. DDD's advice is to accept that such rules hold *eventually*: change one
aggregate in a transaction, announce it with a domain event, and let other aggregates
react in their own transactions.

The unit of work does not forbid changing several aggregates in one transaction, and it
will save them atomically if you do. But the design nudges toward one aggregate per
transaction, because that is what keeps transactions short and conflicts rare.

## A transaction is one unit of work

In this library a **unit of work is one transaction**, and it is **single-use**: it opens
when you enter the block, it ends when you leave it, and it cannot be entered again.
Four reasons:

- **It makes the lifecycle impossible to confuse.** A reusable object needs rules for
  what is left over between transactions (which aggregates are still tracked, which
  events are pending). A single-use object has none of those questions.
- **It lets the unit of work own its database session.** The session is created on entry
  and closed on exit, so nothing else can have started work on it, and a repository kept
  past the end of the block is detectable and fails loudly.
- **It removes the early-exit ambiguity.** There is no public `commit()` or
  `rollback()`: leaving the block normally commits, raising rolls back. There is one
  obvious way to end a transaction, and it cannot be forgotten.
- **Another transaction is cheap.** A factory creates a fresh unit of work, and nothing is
  opened until the block starts.

## The commit sequence

When the block ends normally the unit of work runs a fixed sequence. The order is what
makes the guarantees hold:

```text
   block ends normally
          |
          v
   1. collect events          (before anything can fail)
   2. flush the changes       -+
   3. write the outbox        -+-- one transaction: all or nothing
   4. commit                  -+
   5. release the session
   6. publish events          (only after a real commit)
```

- **Events are collected first**, in a stable order, so they exist even if a later step
  fails (and are then discarded with the rollback).
- **The outbox is written before the commit**, in the same transaction as the change. So
  either the change *and* its outgoing event are stored, or neither is.
- **Events are published after the commit.** A subscriber therefore sees committed data,
  and a rolled-back transaction announces nothing.
- **A failure in 1 to 4 rolls everything back**, publishes nothing, and re-raises. If
  step 6 fails, the error is logged and reported, but it is **not** raised: the data is
  committed, and telling the caller the use case failed would be a lie that invites a
  harmful retry.

If the block ends with an **exception**, the transaction rolls back, nothing is
published, and the exception continues unchanged.

## Concurrent edits

Two transactions that load the same aggregate and change it must not silently overwrite
each other. Each aggregate root has a **version**, and a write is `UPDATE ... WHERE
version = <the one I read>`. If someone else wrote first, no row matches and the writer
fails with `ConcurrencyError`.

### Why the version covers the whole aggregate

SQLAlchemy only bumps a version when it UPDATEs the **root row**. If a change touches only
a child row (a line was added), the root row is not updated, the version stays the same,
and two concurrent edits of *different lines* would both succeed, quietly breaking the
promise that the aggregate is one consistency boundary. So the unit of work bumps the
version **explicitly, once per changed aggregate**, whatever was changed inside it.

### Retrying and locking

A `ConcurrencyError` is **transient**: running the use case again loads fresh data and can
succeed. The library marks such errors but never retries itself, because only the caller
knows whether a use case is safe to repeat.

For aggregates with frequent conflicts you can instead **lock** the root row up front
(`get_by_id_for_update`), so a second writer waits instead of failing. The optimistic
version check keeps working underneath.

## Writing in the right order

When one transaction writes several aggregates, their rows must reach the database in an
order that keeps foreign keys valid. Aggregates reference each other by id, so the
tables are linked by plain foreign keys, and SQLAlchemy does not order a flush by those.
The unit of work derives the order from the **foreign keys of the schema** and writes in
three phases: inserts (referenced tables first), then updates, then deletes (referenced
tables last). This keeps the common cases valid, such as pointing a child at a new
parent before deleting the old one. The limits are documented in [Control the order of
writes](../how-to/control-flush-order.md).

## Failure and cancellation

- **A rollback is shielded from cancellation.** If the surrounding task is cancelled
  while a rollback runs, the rollback finishes first, and then the cancellation continues.
  Abandoning a rollback halfway would leave the connection in an undefined state.
- **A failing rollback never hides the original error.** It is logged, and the error that
  caused it is the one you see.
- **Database errors are translated.** A unique violation becomes `DuplicateError`, a
  conflict, deadlock or serialization failure becomes `ConcurrencyError`. The translation
  happens wherever the error leaves the block, because a deadlock usually surfaces in the
  middle of a query, not at the commit. The original error stays attached as the cause.

## Related

- [Events and the outbox](events-and-the-outbox.md) for steps 3 and 6, and their limits.
- [Why a unit of work is single-use](../faq/why-single-use-unit-of-work.md).
- [Errors](../../reference/errors.md) for every error the unit of work raises.
