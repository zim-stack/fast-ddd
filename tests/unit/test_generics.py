"""The shared type-binding resolver (used by entities, mappers and repositories)."""

from uuid import UUID

from fast_ddd.generics import TypeBindingResolver, describe_arguments


class Root[A, B, C = UUID]:
    pass


class Alpha: ...


class Beta: ...


class Gamma: ...


def resolve(cls: type, min_args: int = 2) -> list[tuple]:
    return TypeBindingResolver(cls, Root, min_args=min_args).resolve()


def test_direct_binding() -> None:
    class Direct(Root[Alpha, Beta]):
        pass

    assert resolve(Direct) == [(Alpha, Beta, UUID)]  # PEP 696 default is filled in


def test_explicit_third_argument_wins_over_the_default() -> None:
    class Direct(Root[Alpha, Beta, int]):
        pass

    assert resolve(Direct) == [(Alpha, Beta, int)]


def test_binding_through_a_generic_intermediate() -> None:
    class Mid[X, Y](Root[X, Y]):
        pass

    class Leaf(Mid[Alpha, Beta]):
        pass

    assert resolve(Leaf) == [(Alpha, Beta, UUID)]


def test_reordered_and_partially_fixed_parameters() -> None:
    class Swap[Y, X](Root[X, Y]):
        pass

    class Fixed[Y](Swap[Y, Alpha]):
        pass

    class Leaf(Fixed[Beta]):
        pass

    assert resolve(Leaf) == [(Alpha, Beta, UUID)]


def test_an_unrelated_class_binds_nothing() -> None:
    class Other: ...

    assert resolve(Other) == []


def test_an_inheriting_subclass_binds_nothing_itself() -> None:
    class Direct(Root[Alpha, Beta]):
        pass

    class Sub(Direct):
        pass

    assert resolve(Sub) == []  # the binding is inherited, not declared


def test_unsubscripted_generic_leaves_type_variables_open() -> None:
    class Mid[X, Y](Root[X, Y]):
        pass

    class Leaf(Mid):
        pass

    (args,) = resolve(Leaf)
    assert all(type(a).__name__ == "TypeVar" for a in args[:2])


def test_conflicting_generic_bases_are_both_reported() -> None:
    class One[X](Root[X, Alpha]):
        pass

    class Two[X](Root[X, Beta]):
        pass

    # pyrefly: ignore[invalid-inheritance]
    class Leaf(One[Gamma], Two[Gamma]):
        pass

    assert resolve(Leaf) == [(Gamma, Alpha, UUID), (Gamma, Beta, UUID)]


def test_arguments_of_the_same_origin_class_are_deduplicated() -> None:
    class Box[T]: ...

    class One[T](Root[Box[T], Alpha]):
        pass

    class Two[T](Root[Box[T], Alpha]):
        pass

    # pyrefly: ignore[invalid-inheritance]
    class Leaf(One[int], Two[str]):
        pass

    assert len(resolve(Leaf)) == 1


def test_describe_arguments() -> None:
    assert describe_arguments((Alpha, Beta)) == "Alpha, Beta"
