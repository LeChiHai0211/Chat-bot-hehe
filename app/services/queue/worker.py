"""Lifespan-managed Messenger queue worker with bounded cross-sender concurrency."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import logging
import threading
import uuid
from typing import Any

from app.services.queue.dispatcher import MessengerDispatcher
from app.services.queue.message_queue import MessengerQueueStore

logger = logging.getLogger(__name__)


class MessengerQueueWorker:
    """Claims per-sender batches from SQLite and executes them with bounded concurrency."""

    def __init__(
        self,
        queue_store: MessengerQueueStore,
        dispatcher: MessengerDispatcher,
        *,
        max_concurrency: int = 10,
        poll_interval_seconds: float = 0.25,
        worker_id: str | None = None,
    ) -> None:
        self.queue_store = queue_store
        self.dispatcher = dispatcher
        self.max_concurrency = max(1, int(max_concurrency))
        self.poll_interval_seconds = max(0.05, float(poll_interval_seconds))
        self.worker_id = worker_id or f"msg-worker-{uuid.uuid4().hex[:8]}"
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._active_lock = threading.Lock()
        self._active_futures: set[Future[Any]] = set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_concurrency,
            thread_name_prefix="msg-dispatch",
        )
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"MessengerQueueWorker-{self.worker_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout_seconds)
        self._thread = None
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=False)
            self._executor = None

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run_batch(self, batch: list[dict[str, Any]], worker_tag: str) -> None:
        ids = [int(item["id"]) for item in batch]
        try:
            self.dispatcher.dispatch_batch(batch)
            self.queue_store.complete_batch(ids=ids, worker_id=worker_tag)
        except Exception as exc:
            logger.exception("Failed dispatching Messenger batch ids=%s", ids)
            self.queue_store.fail_batch(ids=ids, worker_id=worker_tag, error=str(exc))

    def process_once(self, *, ignore_debounce: bool = False, max_batches: int = 20) -> int:
        """Synchronously claim and process up to ``max_batches`` ready batches (used in tests)."""
        self.queue_store.recover_expired_leases()
        processed = 0
        for _ in range(max_batches):
            batch = self.queue_store.claim_next_sender_batch(
                worker_id=self.worker_id,
                ignore_debounce=ignore_debounce,
            )
            if not batch:
                break
            processed += 1
            self._run_batch(batch, self.worker_id)
        return processed

    def _cleanup_finished_futures(self) -> int:
        with self._active_lock:
            done = {f for f in self._active_futures if f.done()}
            self._active_futures -= done
            return len(self._active_futures)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.queue_store.recover_expired_leases()
                in_flight = self._cleanup_finished_futures()
                dispatched_any = False

                while in_flight < self.max_concurrency and not self._stop_event.is_set():
                    batch = self.queue_store.claim_next_sender_batch(
                        worker_id=self.worker_id,
                        ignore_debounce=False,
                    )
                    if not batch:
                        break
                    dispatched_any = True
                    if self._executor is None:
                        self._run_batch(batch, self.worker_id)
                    else:
                        fut = self._executor.submit(self._run_batch, batch, self.worker_id)
                        with self._active_lock:
                            self._active_futures.add(fut)
                            in_flight = len(self._active_futures)

                if dispatched_any:
                    continue
            except Exception:
                logger.exception("MessengerQueueWorker loop error")
            self._stop_event.wait(self.poll_interval_seconds)
