# When not to use this

{{ project_name }} is a good fit for services whose business rules are complex
enough that the domain model should not be tied to the database schema. It is a
poor fit for the rest. This page helps you tell which case you are in, and
what to do instead if the answer is "the rest".

## The short version

If your service mostly **stores and retrieves records**, with little logic beyond
validation, use an Active Record framework (Django with its admin, Tortoise ORM)
or plain SQLAlchemy models. You will write less code and ship faster, and you
lose nothing you would have used.

Reach for {{ project_name }} when the **rules** are the hard part: when
correctness depends on several objects changing together, when the same concept
has meaningful behavior, and when the model needs to evolve independently of the
schema. [Motivation](../../about/motivation.md) has the full reasoning.

## Signs you probably do not need it

| If your service... | Then |
|---|---|
| is mostly create, read, update, delete over tables | CRUD with an Active Record framework is simpler |
| has rules that fit in field validation | validate at the edge; no aggregate needed |
| exists to give admins a screen over data | use the framework's admin |
| is a prototype you may throw away | start simple; introduce a domain model when the rules appear |
| mainly produces reports and read-only views | query the database directly; see below |

A useful test: describe the behavior of an important object in one sentence. If
the sentence is "it stores a name and an email", there is no behavior to
protect. If it is "it can be placed only when it has lines, and cancelling it
releases the reserved stock", there is.

## What this approach costs

None of these are flaws. They are the price of the independence and testability
the approach buys, and they are worth paying only when you get something back.

- **More classes.** Every aggregate and inner entity has a state, a snapshot and
  the class itself. Declaring them is mechanical, but it is more code than one
  Active Record model. Sharing fields between state and snapshot
  ([how-to](../how-to/sharing-state-snapshot-fields.md)) reduces the repetition.
- **A mapping layer.** The domain model and the database are separate, so you map
  between snapshots and storage. A new field touches the state, the snapshot and
  the mapping.
- **Copying.** Building a snapshot copies the state, and rebuilding an aggregate
  from a snapshot copies it back. That is what keeps stored data safe from
  accidental mutation, and it is negligible for ordinary aggregates. It is the
  reason not to load thousands of objects through aggregates just to read them.
- **Indirection.** State is private, so reads go through properties and changes
  go through commands. That discipline is the point, and it is more typing than
  setting an attribute.
- **A vocabulary to learn.** Aggregates, invariants, repositories and units of
  work take time to absorb, and misapplied they produce ceremony without
  benefit.

## Things aggregates are not for

Even in a domain-heavy service, not every operation should go through an
aggregate.

- **Reads and reports.** Aggregates exist to change state while keeping rules
  true. To list orders, show a dashboard or export data, query the database
  directly and return plain data. Loading aggregates to read them wastes the
  copying described above and adds nothing.
- **Bulk updates.** "Mark every order older than a year as archived" is a set
  operation. One SQL statement is better than loading and saving every
  aggregate, as long as it does not bypass a rule that matters. If it does,
  that is a sign the rule needs a home in the domain, not a reason to skip it.
- **Very large aggregates.** An aggregate is loaded and saved as a whole. If one
  holds an unbounded collection (every event ever recorded for a customer, say),
  split it so each aggregate stays small and each transaction touches one of
  them.

## A mixed service is normal

You do not have to choose once for the whole service. A common shape is a small
domain core built with {{ project_name }} around the few concepts where the rules
live, with plain CRUD endpoints for everything else:

- model the **complex** parts (pricing, ordering, scheduling, approvals) as
  aggregates;
- keep **simple reference data** (countries, categories, settings) as ordinary
  tables behind ordinary endpoints;
- answer **queries** straight from the database.

If you are unsure, start with the simplest thing. The signal to introduce an
aggregate is the same as the signal to refactor: the same rule appearing in
several places, an invariant that holds on one code path but not another, or a
change that must keep several objects consistent.

## Related

- [Motivation](../../about/motivation.md)
- [Active Record versus a domain model](active-record-vs-domain-model.md)
- [Entities and aggregates](entities-and-aggregates.md)
- [Persistence](persistence.md)
