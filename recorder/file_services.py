"""Wires segment store + transfer to the live recorder config."""

from __future__ import annotations

from typing import Callable

from recorder.config import RecorderConfig
from recorder.files import SegmentStore, SyncLedger
from recorder.transfer import TransferManager


class RecordingFileServices:
    def __init__(
        self,
        get_config: Callable[[], RecorderConfig],
        *,
        ledger: SyncLedger | None = None,
    ) -> None:
        self._get_config = get_config
        self._ledger = ledger or SyncLedger()
        self.transfer = TransferManager(
            get_config,
            self._get_store,
            ledger=self._ledger,
        )

    def store(self) -> SegmentStore:
        cfg = self._get_config()
        return SegmentStore(cfg.resolved_output_dir(), self._ledger)

    def _get_store(self) -> SegmentStore:
        return self.store()