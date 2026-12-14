# References

The books, patterns and articles these docs build on or cite. Short citations in the text,
such as ([Fowler, 2002](#references)), point here.

## Books

- Eric Evans, *Domain-Driven Design: Tackling Complexity in the Heart of Software* (Addison-Wesley, 2003), ISBN 0321125215. Evans introduces model-driven design, in which the code is the model.
- Martin Fowler, *Patterns of Enterprise Application Architecture* (Addison-Wesley, 2002), ISBN 0321127420, Chapter 10.
- Harry Percival and Bob Gregory, *Architecture Patterns with Python* (O'Reilly, 2020), ISBN 9781492052197. Covers the Repository and Unit of Work patterns, with persistence-ignorant domain code, in Python.
- Vaughn Vernon, *Implementing Domain-Driven Design* (Addison-Wesley, 2013), ISBN 9780321834577. Practical guidance on aggregates, domain events and repositories.

## Patterns from *Patterns of Enterprise Application Architecture*

Martin Fowler's catalogue summarises each pattern and links to its chapter. The ones the
persistence layer is built on:

- [Domain Model](https://martinfowler.com/eaaCatalog/domainModel.html): an object model of the domain that incorporates both behavior and data.
- [Active Record](https://martinfowler.com/eaaCatalog/activeRecord.html): an object that wraps a row in a database table, encapsulates the database access, and adds domain logic on that data. See [Active Record versus a domain model](concepts/active-record-vs-domain-model.md).
- [Data Mapper](https://martinfowler.com/eaaCatalog/dataMapper.html): a layer of mappers that moves data between objects and a database while keeping them independent. The role of the [mapper](glossary.md#mapper).
- [Repository](https://martinfowler.com/eaaCatalog/repository.html): mediates between the domain and data mapping layers using a collection-like interface.
- [Unit of Work](https://martinfowler.com/eaaCatalog/unitOfWork.html): maintains a list of objects affected by a business transaction and coordinates the writing out of changes and the resolution of concurrency problems.
- [Identity Map](https://martinfowler.com/eaaCatalog/identityMap.html): ensures each object is loaded only once, by keeping every loaded object in a map. See [Persistence](concepts/persistence.md).
- [Optimistic Offline Lock](https://martinfowler.com/eaaCatalog/optimisticOfflineLock.html) and [Pessimistic Offline Lock](https://martinfowler.com/eaaCatalog/pessimisticOfflineLock.html): the two ways to prevent conflicts between concurrent business transactions. See [Handle concurrent updates](how-to/handle-concurrency.md).
- [Coarse-Grained Lock](https://martinfowler.com/eaaCatalog/coarseGrainedLock.html): locks a set of related objects with a single lock, which is what the version of an aggregate root does for the aggregate.
- [Separated Interface](https://martinfowler.com/eaaCatalog/separatedInterface.html): defines an interface in a separate package from its implementation, the idea behind ports and adapters.
- [Value Object](https://martinfowler.com/eaaCatalog/valueObject.html): a small simple object, like money or a date range, whose equality is not based on identity.

## Articles

- Martin Fowler, "Anemic Domain Model," martinfowler.com bliki, 25 November 2003, [https://martinfowler.com/bliki/AnemicDomainModel.html](https://martinfowler.com/bliki/AnemicDomainModel.html)
- Chris Richardson, [Pattern: Transactional outbox](https://microservices.io/patterns/data/transactional-outbox), microservices.io. The outbox pattern behind [Events and the outbox](concepts/events-and-the-outbox.md).
- Chris Richardson, [Pattern: Polling publisher](https://microservices.io/patterns/data/polling-publisher.html), microservices.io. The way `relay_once` reads the outbox, and the source of the warning that publishing events in order is tricky.
- Chris Richardson, [Pattern: Transaction log tailing](https://microservices.io/patterns/data/transaction-log-tailing.html), microservices.io. The alternative to polling.

## Documentation of tools used

- SQLAlchemy, [Configuring a Version Counter](https://docs.sqlalchemy.org/orm/versioning.html). The mechanism behind optimistic locking.
- SQLAlchemy, [Asynchronous I/O (asyncio)](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html). Including why implicit lazy loading is not available, and why sessions are created with `expire_on_commit=False`.

## About this documentation

The pages are organised after the [Diátaxis](https://diataxis.fr) framework: a tutorial
to learn from, how-to guides to get things done, explanation to understand why, and
reference to look things up.
