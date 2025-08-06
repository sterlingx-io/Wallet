import asyncio
import logging
from enum import Enum, auto
from typing import Optional, Callable, Dict, Any

class WalletState(Enum):
    DISCONNECTED = auto()
    CONNECTING = auto()
    SYNCING = auto()
    READY = auto()
    ERROR = auto()

class WalletStateManager:
    def __init__(self):
        self._state = WalletState.DISCONNECTED
        self._state_lock = asyncio.Lock()
        self._state_change_callbacks = []
        self._error: Optional[Exception] = None
        self._sync_progress = 0.0
        self._sync_progress_lock = asyncio.Lock()

    @property
    def state(self) -> WalletState:
        return self._state

    @property
    def error(self) -> Optional[Exception]:
        return self._error

    @property
    def sync_progress(self) -> float:
        return self._sync_progress

    def add_state_change_callback(self, callback: Callable[[WalletState, Optional[Exception]], None]):
        self._state_change_callbacks.append(callback)

    async def set_state(self, new_state: WalletState, error: Optional[Exception] = None):
        async with self._state_lock:
            old_state = self._state
            self._state = new_state
            self._error = error

        # Notify callbacks
        for callback in self._state_change_callbacks:
            try:
                callback(new_state, error)
            except Exception as e:
                logging.error(f"Error in state change callback: {e}")

    async def set_sync_progress(self, progress: float):
        async with self._sync_progress_lock:
            self._sync_progress = progress

    async def connect(self):
        await self.set_state(WalletState.CONNECTING)
        try:
            # Simulate connection
            await asyncio.sleep(1)
            await self.set_state(WalletState.READY)
        except Exception as e:
            await self.set_state(WalletState.ERROR, e)
            raise

    async def start_sync(self):
        await self.set_state(WalletState.SYNCING)
        try:
            # Simulate sync
            for i in range(101):
                await self.set_sync_progress(i / 100)
                await asyncio.sleep(0.1)
            await self.set_state(WalletState.READY)
        except Exception as e:
            await self.set_state(WalletState.ERROR, e)
            raise

    async def disconnect(self):
        await self.set_state(WalletState.DISCONNECTED) 