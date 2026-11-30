"""Exclusão mútua: mutex com fila de espera (FIFO) e detecção de deadlock.

lock()   mutex livre → a thread vira dona e segue; ocupado → a thread vai para a
         fila de espera do mutex e fica BLOQUEADA (sem espera ocupada).
unlock() o mutex passa direto para a primeira thread da fila (hand-off), que volta
         a PRONTO já como dona; sem ninguém esperando, fica livre.

Deadlock: ao bloquear, o kernel segue o grafo de espera (thread → mutex → dono →
mutex que o dono espera → ...). Se voltar à própria thread, há um ciclo.
"""

from collections import deque
from dataclasses import dataclass, field


@dataclass
class Mutex:
    name: str
    owner: object | None = None  # Thread
    waiters: deque = field(default_factory=deque)
    acquisitions: int = 0
    contentions: int = 0

    @property
    def locked(self) -> bool:
        return self.owner is not None


def find_cycle(thread, mutex) -> list | None:
    """Threads do ciclo de espera se `thread` passar a esperar `mutex` (ou None)."""
    chain, seen = [thread], {id(thread)}
    owner = mutex.owner
    while owner is not None:
        if owner is thread:
            return chain
        if id(owner) in seen:
            return None
        seen.add(id(owner))
        chain.append(owner)
        waiting = owner.waiting_mutex
        owner = waiting.owner if waiting is not None else None
    return None
