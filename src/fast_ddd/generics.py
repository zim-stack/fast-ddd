"""Resolve the type arguments a class binds on a generic base class.

A class can bind the type parameters of a generic base *directly*:

    class Order(Aggregate[UUID, OrderSnapshot, OrderState]): ...

or *indirectly*, through generic intermediate bases that pass their own type
variables up the chain:

    class User[M, S](Aggregate[UUID, M, S], abstract=True): ...
    class Candidate(User[CandidateSnapshot, CandidateState]): ...

`TypeBindingResolver` follows the chain from the class up to the *target*
generic base (`Aggregate`, `AggregateMapper`, `AlchemyRepository`, ...) and
returns the concrete arguments, substituting each type variable on the way.
It is used wherever the library derives behavior from type arguments, so the
rules are the same for entities, mappers and repositories.

Most users never call this directly: it is what lets `Entity`, mappers and
repositories read their type arguments, however many generic bases they pass
through.

Only public `typing` introspection (`get_origin`, `get_args` and the
`__parameters__` attribute) is used.
"""

from typing import Any, TypeVar, get_args, get_origin


class TypeBindingResolver:
    """Find the arguments `cls` binds on the generic base `target`.

    Args:
        cls: The class whose own bases are inspected.
        target: The generic base class whose arguments are wanted. The walk
            stops at `target` and never goes above it.
        min_args: How many arguments a subscripted `target` must carry for the
            binding to count. Type parameters with defaults (PEP 696) are
            filled in by Python, so this is normally the full arity.
    """

    def __init__(self, cls: type, target: type, *, min_args: int = 1) -> None:
        self._cls = cls
        self._target = target
        self._min_args = min_args

    def resolve(self) -> list[tuple[Any, ...]]:
        """Return the distinct bindings the class's own bases resolve to.

        An empty list means the class does not bind the target itself (it may
        still inherit a binding from a concrete parent). More than one entry
        means two generic bases resolve to different classes, which callers
        should reject.
        """
        return self._dedupe(self._from_bases(self._cls, {}))

    def _from_bases(
        self, owner: type, mapping: dict[Any, Any]
    ) -> list[tuple[Any, ...]]:
        """Walk the direct bases declared by `owner`, collecting every binding."""
        found: list[tuple[Any, ...]] = []
        # `__orig_bases__` holds the subscripted generic bases (`Base[A, B]`);
        # it is only present in the class's own namespace when it has any.
        for base in owner.__dict__.get("__orig_bases__", owner.__bases__):
            found += self._walk(base, mapping)
        return found

    def _walk(self, base: Any, mapping: dict[Any, Any]) -> list[tuple[Any, ...]]:
        """Resolve one base to the arguments of `target`, if it leads there.

        `mapping` says which argument each type variable of the class that
        declared `base` received, so a generic intermediate such as
        `User[M, S]` hands its arguments up the chain until `target[...]` is
        reached.
        """
        origin = get_origin(base) or base
        if not (isinstance(origin, type) and issubclass(origin, self._target)):
            return []
        args = tuple(self._subst(a, mapping) for a in get_args(base))
        if origin is self._target:
            return [args] if len(args) >= self._min_args else []
        params = getattr(origin, "__parameters__", ())
        if not params:  # a plain class: its binding, if any, is inherited
            return []
        # An unsubscripted generic maps to {}, so its type variables stay open.
        return self._from_bases(origin, dict(zip(params, args)))

    @classmethod
    def _subst(cls, arg: Any, mapping: dict[Any, Any]) -> Any:
        """Replace known type variables in an argument, also inside aliases."""
        if isinstance(arg, TypeVar):
            return mapping.get(arg, arg)
        params = getattr(arg, "__parameters__", ())
        if params and get_origin(arg) is not None:  # an alias such as Snap[M]
            return arg[tuple(cls._subst(p, mapping) for p in params)]
        return arg

    @staticmethod
    def _dedupe(found: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
        """Drop repeated resolutions.

        Arguments are compared by their origin class, because that is what gets
        bound: `Snap[str]` and `Snap[int]` are the same snapshot class.
        """
        unique: list[tuple[Any, ...]] = []
        seen: list[tuple[Any, ...]] = []
        for args in found:
            key = tuple(get_origin(a) or a for a in args)
            if key not in seen:
                seen.append(key)
                unique.append(args)
        return unique


def describe_arguments(args: tuple[Any, ...]) -> str:
    """Human-readable form of a resolved argument tuple, for error messages."""
    return ", ".join(getattr(a, "__qualname__", None) or repr(a) for a in args)
