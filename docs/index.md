---
hide:
  - navigation
---

--8<-- "README.md:heading"

--8<-- "README.md:overview"

--8<-- "README.md:installation"

--8<-- "README.md:minimal-example"


## Is this for you?

{{ project_name }} targets services, including small microservices, whose business
logic is complex enough that the domain model should not be tied to the database schema.

If your service is mostly CRUD, an Active Record framework such as Django
(with its admin) is probably the better choice. See [Motivation](about/motivation.md)
for the full reasoning and the [trade-offs](learn/concepts/when-not-to-use-this.md).


## Where to go next

The documentation follows four kinds of need: learning, doing, understanding and
looking up.

| I want to...                         | Go to                                         |
| ------------------------------------ | --------------------------------------------- |
| Understand why this exists           | [Motivation](about/motivation.md)                   |
| Get something running in 5 minutes   | [Quickstart](learn/getting-started.md)   |
| Learn step by step                   | [Tutorial](learn/tutorial/index.md)                 |
| Understand the concepts              | [Concepts](learn/concepts/ddd-primer.md)            |
| Model entities and aggregates        | [Entities and aggregates](learn/concepts/entities-and-aggregates.md) |
| Understand how storing works         | [Persistence](learn/concepts/persistence.md) and [Transactions and consistency](learn/concepts/transactions-and-consistency.md) |
| Solve a specific problem             | [How-to guides](learn/how-to/add-a-field.md)        |
| Look up an error                     | [Errors](reference/errors.md)                       |
| Look up the API                      | [API reference](reference/API%20reference/application.md) |
