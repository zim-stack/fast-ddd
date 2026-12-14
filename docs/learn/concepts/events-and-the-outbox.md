# Events and the outbox

When something important happens in a domain, other parts of the system often need to
know. This page explains the two ways {{ project_name }} gets that news out, what each
one guarantees, and why the second one exists.

## Two kinds of event, two audiences

A **domain event** (`OrderPlaced`) is a fact inside your service, recorded by an
aggregate. It is part of your model, and you may rename it or reshape it whenever the
model changes.

An **integration event** (`OrderPlacedV1`) is a message **to other systems**. Other teams
and services depend on its shape, so it is a published contract that changes slowly and
carefully, with versions.

They are separate on purpose. If every domain event were published as it is, every
refactoring of the model would risk breaking consumers. So the library asks you to say,
event by event, which domain events leave the service and what they look like when they
do. Events your mapper maps to nothing stay internal.

## Telling the same process: in-process events

The simplest reaction runs in the same process: after a transaction commits, the unit of
work hands the events to a publisher, and subscribers react.

```text
   use case --> [ transaction: change ] --commit--> publish --> subscribers
```

This is cheap and fast, and good for things like updating a cache or starting a follow-up
use case. Its guarantee is **at most once**: the events are published *after* the commit,
so if the process dies between the two, the change is saved and the announcement is
lost.

## The dual-write problem

Now suppose you must tell **another service**. The obvious code does two things: save the
change, then send a message. Each can fail independently:

```text
   save the order  ---- ok ---->  send the message
                                      |
                                      +-- fails: the order exists, nobody was told
   (or, with the steps reversed)
   send the message ---- ok ---->  save the order
                                      |
                                      +-- fails: told everyone about an order that does not exist
```

You cannot make a database and a message broker commit together without a distributed
transaction, which most systems avoid. This is the **dual-write problem**, and no amount
of careful ordering solves it.

## The outbox

The *transactional outbox* turns two writes to two systems into **one write to one
system**, plus a second, retryable step:

```text
   transaction:                                   later, separately:
   +--------------------------------+            +----------------------------+
   | save the order                 |            | relay: read undispatched   |
   | save the event in the outbox   |  ------->  | publish it to the broker   |
   | commit  (both or neither)      |            | mark it dispatched         |
   +--------------------------------+            +----------------------------+
```

The event is written to an **outbox table in the same transaction** as the change. If the
transaction rolls back, so does the event. If it commits, the event is durably stored,
even if the process dies a microsecond later. A separate **relay** reads the outbox and
publishes to the broker.

### What it guarantees

- **No lost announcements.** A committed change always has its event stored.
- **No phantom announcements.** A rolled-back change leaves no event behind.
- **At-least-once delivery.** The relay publishes before it marks a record dispatched,
  so a crash between the two means the record is published **again**.

### What it does not

- **It does not prevent duplicates.** Consumers must tolerate receiving the same message
  twice, usually by remembering the id of the records they have handled. Every record has
  a unique `id` for this.
- **It is not instant.** There is a delay between the commit and the relay's next poll.
- **It does not give a global order.** See below.

## Ordering

Order is the guarantee people assume and should not.

- **Within one aggregate**, events keep the order they were recorded in. A transaction
  collects each aggregate's events in order, and merges events of *different* aggregates
  by their `occurred_at` time **without ever reordering one aggregate's own events** (a
  plain sort could, if the clock stepped backwards).
- **Within one transaction**, the outbox records keep that order too: they are stamped one
  microsecond apart, so ties never fall back to a random id.
- **Across transactions**, order is **not guaranteed**. Two transactions can commit in the
  opposite order of their timestamps, and a relay reading the table may see the later one
  first. If a consumer needs the events of one aggregate in order, partition by the
  record's `aggregate_id`, and rely on the aggregate's version to detect gaps.

A global order across all aggregates is rarely needed, and costly to provide. Design
consumers to not depend on it.

## Which one should I use?

| | In-process events | Outbox |
|---|---|---|
| Audience | Your own process | Other services |
| Survives a crash after commit | No | Yes |
| Delivery | At most once | At least once |
| Extra moving parts | None | A table and a relay process |
| Good for | Caches, follow-up use cases, projections that can be rebuilt | Anything another system must not miss |

They combine: an aggregate records one domain event, and it can be both published
in-process and, through the mapper, written to the outbox.

## Alternatives

The outbox is one of several solutions to the dual-write problem. **Change data capture**
(tools that read the database's own transaction log) removes the relay but adds
infrastructure. **Event sourcing** makes the events themselves the source of truth, which
is a different persistence model altogether. The outbox is the smallest step that needs
nothing but the database you already have.

## Related

- [Use the transactional outbox](../how-to/use-the-outbox.md) to switch it on.
- [React to domain events](../how-to/react-to-domain-events.md) for in-process handlers.
- [Transactions and consistency](transactions-and-consistency.md) for the commit sequence
  both rely on.
