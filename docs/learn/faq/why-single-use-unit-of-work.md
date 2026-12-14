# Why is a unit of work single-use?

A unit of work in {{ project_name }} is one transaction: you enter it once, and when the
block ends it is finished. There is no `commit()` to call, and it creates and closes its
own session. These are deliberate, and this page gives the reasons in question form.

## Why can't I use one instance for several transactions?

Because "reusable" needs answers to questions a single-use object never has to ask. What
happens to the aggregates tracked by the first transaction when the second begins? Which
events are still pending? Is the session still usable after a failed commit? A unit of
work that is **one transaction** has no leftovers, so none of those states can exist.

If you need another transaction, ask the factory for another unit of work. It costs
nothing until the block is entered.

## Why is there no public `commit()` or `rollback()`?

Two ways to end a transaction (the block, and a method call) mean two ways to get it
wrong: forgetting to commit, committing twice, rolling back and then letting the block
commit anyway. With one rule instead (**leaving the block normally commits, raising rolls
back**), there is exactly one thing to know.

To abort, raise. If your use case decides, halfway through, that it must not go on,
raise the error that says why:

<!-- docs-test: skip -->
```python
async with uow:
    order = await uow.orders.get_by_id(order_id)
    if order is None:
        raise OrderNotFound(order_id)  # the transaction rolls back
    order.place()
```

An early `rollback()` that lets the block exit quietly would also let a bug swallow a
failure: the use case would "succeed" while its work was discarded.

## Why does the unit of work create its own session?

So that **nobody else has touched it**. A session that was used before the block (even
by a read) has already started a transaction, and a unit of work that adopted it would
commit that earlier work along with its own. Creating the session on entry and closing it
on exit makes the unit of work the only user, from the first statement to the last.

For tests that must control the session (for example to run inside an outer transaction)
you can pass a **clean** session instead. The unit of work then refuses a session that
already has a transaction in progress, and does not close it afterwards.

## Why does my repository raise after the block?

Because the session is gone. A repository reads its session from the unit of work on every
call, so one kept past the end of the block raises `UnitOfWorkStateError` instead of
silently opening a new transaction nobody commits. The same goes for creating a
repository's work *before* entering the block. Create repositories inside the block, which
is what `cached_property` on the unit of work does.

## Does single-use limit what I can build?

No. Anything that needs several transactions (a worker handling many messages, an event
handler, a use case with a step outside the database in the middle) uses a **factory** and
opens one unit of work per transaction. That also matches the advice to keep transactions
short: do slow work, such as calling another service, *between* transactions, never
inside one.

## Related

- [Unit of work](../tutorial/unit-of-work.md), the tutorial chapter.
- [Transactions and consistency](../concepts/transactions-and-consistency.md) for the
  commit sequence.
