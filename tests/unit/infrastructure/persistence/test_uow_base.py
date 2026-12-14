"""UnitOfWorkBase, driven through a scripted fake backend (no database)."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest

from fast_ddd.application.ports.exceptions import (
    ConcurrencyError,
    DuplicateError,
    UnitOfWorkStateError,
)
from fast_ddd.domain.events import DomainEvent
from fast_ddd.infrastructure.persistence.uow_base import UowPhase

from .fake_uow import (
    FakePublisher,
    FakeSession,
    FakeUow,
    Internal,
    Ping,
    order_with_events,
    ping_writer,
    register,
)


def at(seconds: int) -> datetime:
    return datetime(2030, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)


class TestLifecycle:
    async def test_a_new_unit_of_work_is_not_active(self) -> None:
        uow = FakeUow()

        assert uow.phase is UowPhase.NEW
        assert not uow.committed and not uow.rolled_back
        with pytest.raises(UnitOfWorkStateError, match="no open transaction"):
            uow.assert_in_transaction()
        with pytest.raises(UnitOfWorkStateError):
            _ = uow.session

    async def test_entering_opens_the_transaction(self) -> None:
        uow = FakeUow()

        async with uow as entered:
            assert entered is uow
            assert uow.phase is UowPhase.ACTIVE
            uow.assert_in_transaction()

    async def test_a_clean_exit_commits(self) -> None:
        uow = FakeUow()

        async with uow:
            pass

        assert uow.phase is UowPhase.COMMITTED and uow.committed
        assert not uow.rolled_back

    async def test_the_session_exists_only_inside_the_block(self) -> None:
        uow = FakeUow()

        async with uow:
            assert isinstance(uow.session, FakeSession)

        with pytest.raises(UnitOfWorkStateError):
            _ = uow.session

    async def test_a_unit_of_work_is_single_use(self) -> None:
        uow = FakeUow()
        async with uow:
            pass

        with pytest.raises(UnitOfWorkStateError, match="single-use"):
            async with uow:
                pass

        assert (
            uow.log.count("open") == 1
        )  # the second attempt never reached the backend

    async def test_it_cannot_be_entered_again_while_active(self) -> None:
        uow = FakeUow()

        async with uow:
            with pytest.raises(UnitOfWorkStateError, match="single-use"):
                async with uow:
                    pass

    async def test_the_error_for_reuse_says_what_to_do(self) -> None:
        uow = FakeUow()
        async with uow:
            pass

        with pytest.raises(UnitOfWorkStateError, match="factory"):
            async with uow:
                pass

    async def test_nothing_can_be_registered_after_the_block(self) -> None:
        uow = FakeUow()
        async with uow:
            pass

        with pytest.raises(UnitOfWorkStateError, match="no active transaction"):
            register(uow, order_with_events(1))

    async def test_nothing_can_be_registered_before_the_block(self) -> None:
        with pytest.raises(UnitOfWorkStateError):
            register(FakeUow(), order_with_events(1))

    async def test_there_is_no_public_commit_or_rollback(self) -> None:
        # A clean exit commits, raising aborts: one obvious way to end a transaction.
        uow = FakeUow()

        assert not hasattr(uow, "commit") and not hasattr(uow, "rollback")

    async def test_returning_from_inside_the_block_commits(self) -> None:
        uow = FakeUow()

        async def use_case() -> str:
            async with uow:
                return "result"

        assert await use_case() == "result"
        assert uow.committed

    async def test_a_failure_while_opening_releases_and_spoils_the_instance(
        self,
    ) -> None:
        uow = FakeUow(fail_at="open")

        with pytest.raises(RuntimeError, match="open failed"):
            async with uow:
                pass

        assert "close" in uow.log and uow.rolled_back
        with pytest.raises(UnitOfWorkStateError, match="single-use"):
            async with uow:
                pass


class TestCommitSequence:
    async def test_the_steps_run_in_the_fixed_order(self) -> None:
        log: list[str] = []
        uow = FakeUow(log=log, publisher=FakePublisher(log), writer=ping_writer())

        async with uow:
            register(uow, order_with_events(1, Ping(label="a")))

        assert log == [
            "open",
            "flush",
            "outbox",
            "commit",
            "verify",
            "close",
            "publish",
        ]

    async def test_without_collaborators_only_the_database_steps_run(self) -> None:
        uow = FakeUow()

        async with uow:
            register(uow, order_with_events(1, Ping(label="a")))

        assert uow.log == ["open", "flush", "commit", "verify", "close"]

    async def test_a_block_that_changed_nothing_still_commits(self) -> None:
        uow = FakeUow()

        async with uow:
            pass

        assert "commit" in uow.log and "outbox" not in uow.log

    async def test_the_outbox_is_skipped_when_no_event_leaves_the_service(self) -> None:
        uow = FakeUow(writer=ping_writer())

        async with uow:
            register(
                uow, order_with_events(1, Internal())
            )  # the mapper keeps it internal

        assert "outbox" not in uow.log

    async def test_outbox_records_are_written_in_the_transaction_with_their_aggregate(
        self,
    ) -> None:
        uow = FakeUow(writer=ping_writer())

        async with uow:
            register(uow, order_with_events(7, Ping(label="x")))

        (record,) = uow.outbox.records
        assert record.event_type == "ping.v1"
        assert record.payload == {"label": "x", "event_type": "ping.v1"}
        assert (record.aggregate_type, record.aggregate_id) == ("Order", "7")

    async def test_tracked_aggregates_are_forgotten_after_the_block(self) -> None:
        uow = FakeUow()

        async with uow:
            register(uow, order_with_events(1))

        assert list(uow.identity_map.values()) == []

    async def test_events_are_published_merged_by_time_across_aggregates(self) -> None:
        publisher = FakePublisher([])
        uow = FakeUow(publisher=publisher)

        async with uow:
            register(
                uow,
                order_with_events(
                    1,
                    Ping(label="a1", occurred_at=at(1)),
                    Ping(label="a3", occurred_at=at(3)),
                ),
            )
            register(uow, order_with_events(2, Ping(label="b2", occurred_at=at(2))))

        assert [e.label for e in publisher.batches[0] if isinstance(e, Ping)] == [
            "a1",
            "b2",
            "a3",
        ]


class TestFailures:
    @pytest.mark.parametrize("step", ["flush", "outbox", "commit"])
    async def test_a_failing_step_rolls_back_and_publishes_nothing(
        self, step: str
    ) -> None:
        log: list[str] = []
        publisher = FakePublisher(log)
        uow = FakeUow(log=log, fail_at=step, publisher=publisher, writer=ping_writer())

        with pytest.raises(RuntimeError, match=f"{step} failed"):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))

        assert "rollback" in log and "publish" not in log
        assert uow.rolled_back and not uow.committed
        assert "close" in log  # resources are always released

    async def test_steps_after_the_failing_one_do_not_run(self) -> None:
        uow = FakeUow(fail_at="flush", writer=ping_writer())

        with pytest.raises(RuntimeError):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))

        assert "outbox" not in uow.log and "commit" not in uow.log

    async def test_an_exception_in_the_block_rolls_back_and_propagates(self) -> None:
        publisher = FakePublisher([])
        uow = FakeUow(publisher=publisher)

        with pytest.raises(ValueError, match="business rule"):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))
                raise ValueError("business rule")

        assert uow.rolled_back
        assert "flush" not in uow.log and "commit" not in uow.log
        assert (
            publisher.batches == []
        )  # events of a rolled-back transaction are dropped

    async def test_a_failing_rollback_does_not_mask_the_original_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        uow = FakeUow(fail_at="rollback", error=RuntimeError("rollback broke"))

        with (
            caplog.at_level(logging.ERROR),
            pytest.raises(ValueError, match="the real problem"),
        ):
            async with uow:
                raise ValueError("the real problem")

        assert "Rolling back" in caplog.text
        assert uow.rolled_back

    async def test_a_failure_to_close_after_commit_is_logged_not_raised(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        uow = FakeUow(fail_at="close")

        with caplog.at_level(logging.ERROR):
            async with uow:
                pass

        assert uow.committed
        assert "Closing the resources" in caplog.text

    async def test_the_instance_is_spoiled_after_a_failure(self) -> None:
        uow = FakeUow(fail_at="flush")
        with pytest.raises(RuntimeError):
            async with uow:
                pass

        with pytest.raises(UnitOfWorkStateError, match="single-use"):
            async with uow:
                pass

    async def test_a_commit_sequence_that_fails_leaves_the_phase_rolled_back(
        self,
    ) -> None:
        uow = FakeUow(fail_at="commit")
        with pytest.raises(RuntimeError):
            async with uow:
                pass

        assert uow.phase is UowPhase.ROLLED_BACK


class TestCancellation:
    async def test_a_cancellation_rolls_back_and_propagates(self) -> None:
        uow = FakeUow(fail_at="flush", error=asyncio.CancelledError())

        with pytest.raises(asyncio.CancelledError):
            async with uow:
                pass

        assert "rollback-done" in uow.log and uow.rolled_back

    async def test_a_cancellation_in_the_block_rolls_back(self) -> None:
        uow = FakeUow()

        with pytest.raises(asyncio.CancelledError):
            async with uow:
                raise asyncio.CancelledError()

        assert uow.rolled_back and "commit" not in uow.log

    async def test_a_rollback_finishes_even_if_it_is_cancelled_while_running(
        self,
    ) -> None:
        uow = FakeUow(fail_at="flush", rollback_delay=0.05)

        async def use_case() -> None:
            async with uow:
                pass

        task = asyncio.create_task(use_case())
        await asyncio.sleep(0.01)  # the flush failed; the rollback is now sleeping
        assert "rollback" in uow.log and "rollback-done" not in uow.log
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert "rollback-done" in uow.log  # the shield let it complete first


class TestErrorTranslation:
    async def test_a_database_error_leaving_the_block_is_translated(self) -> None:
        cause = KeyError("duplicate")
        uow = FakeUow(
            translate=lambda f: DuplicateError(constraint="uq") if f is cause else None
        )

        with pytest.raises(DuplicateError) as info:
            async with uow:
                raise cause

        assert info.value.constraint == "uq"
        assert info.value.__cause__ is cause
        assert uow.rolled_back

    async def test_a_failure_during_the_commit_sequence_is_translated(self) -> None:
        uow = FakeUow(
            fail_at="flush",
            translate=lambda f: (
                ConcurrencyError() if isinstance(f, RuntimeError) else None
            ),
        )

        with pytest.raises(ConcurrencyError) as info:
            async with uow:
                pass

        assert isinstance(info.value.__cause__, RuntimeError)

    async def test_an_error_nothing_maps_propagates_unchanged(self) -> None:
        problem = ValueError("not a database error")
        uow = FakeUow()

        with pytest.raises(ValueError) as info:
            async with uow:
                raise problem

        assert info.value is problem

    async def test_the_translation_hook_sees_every_failure_exactly_once(self) -> None:
        seen: list[BaseException] = []

        def translate(failure: BaseException) -> Exception | None:
            seen.append(failure)
            return None

        uow = FakeUow(fail_at="commit", translate=translate)
        with pytest.raises(RuntimeError):
            async with uow:
                pass

        assert len(seen) == 1


class TestEventDispatch:
    async def test_events_are_published_once_after_the_commit(self) -> None:
        log: list[str] = []
        publisher = FakePublisher(log)
        uow = FakeUow(log=log, publisher=publisher)

        async with uow:
            register(uow, order_with_events(1, Ping(label="a")))

        assert len(publisher.batches) == 1
        assert log.index("commit") < log.index("publish")

    async def test_nothing_is_published_when_nothing_happened(self) -> None:
        publisher = FakePublisher([])
        uow = FakeUow(publisher=publisher)

        async with uow:
            register(uow, order_with_events(1))  # no events recorded

        assert publisher.batches == []

    async def test_a_failing_publisher_does_not_fail_the_committed_use_case(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        publisher = FakePublisher([], error=RuntimeError("bus is down"))
        uow = FakeUow(publisher=publisher)

        with caplog.at_level(logging.ERROR):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))

        assert uow.committed  # no exception reached the caller
        assert "the data is committed" in caplog.text

    async def test_the_dispatch_error_callback_receives_the_error_and_the_events(
        self,
    ) -> None:
        reported: list[tuple[Exception, list[DomainEvent]]] = []
        error = RuntimeError("bus is down")
        uow = FakeUow(
            publisher=FakePublisher([], error=error),
            on_dispatch_error=lambda e, events: reported.append((e, list(events))),
        )

        async with uow:
            register(uow, order_with_events(1, Ping(label="a")))

        ((reported_error, events),) = reported
        assert reported_error is error
        assert [e.label for e in events if isinstance(e, Ping)] == ["a"]

    async def test_a_failing_dispatch_callback_is_contained(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        def broken(_error: Exception, _events: object) -> None:
            raise RuntimeError("callback broke")

        uow = FakeUow(
            publisher=FakePublisher([], error=RuntimeError("down")),
            on_dispatch_error=broken,
        )

        with caplog.at_level(logging.ERROR):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))

        assert uow.committed and "callback itself failed" in caplog.text

    async def test_a_cancellation_while_publishing_still_propagates(self) -> None:
        uow = FakeUow(publisher=FakePublisher([], error=asyncio.CancelledError()))

        with pytest.raises(asyncio.CancelledError):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))

        assert uow.committed  # the transaction was already safe

    async def test_the_publisher_sees_the_events_after_resources_were_released(
        self,
    ) -> None:
        log: list[str] = []
        uow = FakeUow(log=log, publisher=FakePublisher(log))

        async with uow:
            register(uow, order_with_events(1, Ping(label="a")))

        assert log.index("close") < log.index("publish")


class TestSafetyNet:
    async def test_a_failing_verification_stops_publishing_and_releases_resources(
        self,
    ) -> None:
        log: list[str] = []
        publisher = FakePublisher(log)
        uow = FakeUow(
            log=log,
            publisher=publisher,
            fail_at="verify",
            error=UnitOfWorkStateError("exited without commit or rollback"),
        )

        with pytest.raises(UnitOfWorkStateError, match="without commit or rollback"):
            async with uow:
                register(uow, order_with_events(1, Ping(label="a")))

        assert "publish" not in log and "close" in log

    async def test_verification_is_skipped_when_the_block_raised(self) -> None:
        uow = FakeUow()

        with pytest.raises(ValueError):
            async with uow:
                raise ValueError("x")

        assert "verify" not in uow.log
