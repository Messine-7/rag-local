"""File d'attente des questions devant le serveur de modèles (phase 7.2).

Le GPU traite au plus LLM_MAX_CONCURRENT questions à la fois (comme OLLAMA_NUM_PARALLEL).
Sans cette file, l'API envoyait tout à Ollama, qui mettait le surplus dans sa propre file :
l'utilisateur attendait sans le savoir (20 s sans signe de vie à 20 utilisateurs, test de
charge du 2026-11-30). La file rend l'attente visible et bornée :
- une place par question, de la préparation (aiguillage, reformulation, SQL) à la fin de la
  réponse : une question ne repasse pas plusieurs fois dans la file ;
- attente sans connexion à la base (le pool de l'API n'en a que 10) ;
- position et attente estimée, pour l'évènement SSE « queued » ;
- au-delà de LLM_MAX_QUEUE questions en attente : refus immédiat (503, Retry-After).

Ordre d'arrivée respecté. La file est en mémoire, dans le processus de l'API (un seul
processus uvicorn) : avec plusieurs processus, chacun aurait la sienne.
"""

import asyncio
import math
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


class QueueFull(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__(f"trop de questions en attente, réessayez dans {retry_after} s")
        self.retry_after = retry_after


@dataclass(eq=False)
class Ticket:
    future: asyncio.Future = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )
    granted_at: float | None = None  # place obtenue (None : en attente)

    @property
    def granted(self) -> bool:
        return self.granted_at is not None

    async def wait(self, timeout: float | None = None) -> bool:
        """Attend la place, au plus timeout secondes ; True si elle est obtenue."""
        if not self.granted:
            await asyncio.wait({self.future}, timeout=timeout)
        return self.granted


class LLMQueue:
    def __init__(self, slots: int, max_waiting: int, initial_seconds: float = 3.0) -> None:
        self.slots = max(1, slots)
        self.max_waiting = max(0, max_waiting)
        self.active = 0
        self._waiting: deque[Ticket] = deque()
        # Durée moyenne d'occupation d'une place (moyenne glissante), pour estimer l'attente
        self.average_seconds = initial_seconds

    @property
    def waiting(self) -> int:
        return len(self._waiting)

    def estimate(self, position: int) -> float:
        """Attente estimée pour la position donnée (1 : la prochaine à passer)."""
        return position * self.average_seconds / self.slots

    def would_wait(self) -> bool:
        """Une question qui arrive maintenant devrait-elle attendre ?"""
        return self.active >= self.slots or bool(self._waiting)

    def check(self) -> None:
        """QueueFull si une nouvelle question devrait attendre et que la file est pleine."""
        if self.active >= self.slots and self.waiting >= self.max_waiting:
            raise QueueFull(max(1, math.ceil(self.estimate(self.waiting + 1))))

    def join(self) -> Ticket:
        """Prend un ticket : place tout de suite si une est libre et que personne n'attend,
        sinon en fin de file. Toujours suivi de leave(), même en cas d'erreur."""
        ticket = Ticket()
        if self.active < self.slots and not self._waiting:
            self._grant(ticket)
        else:
            self._waiting.append(ticket)
        return ticket

    def position(self, ticket: Ticket) -> int:
        """1 : prochaine à passer ; 0 : place obtenue (ou ticket inconnu)."""
        try:
            return self._waiting.index(ticket) + 1
        except ValueError:
            return 0

    def leave(self, ticket: Ticket) -> None:
        """Rend la place (ou quitte la file sans l'avoir eue), et la donne à la suivante."""
        if ticket.granted:
            seconds = time.monotonic() - (ticket.granted_at or 0.0)
            self.average_seconds = 0.8 * self.average_seconds + 0.2 * seconds
            self.active -= 1
            ticket.granted_at = None
        else:
            try:
                self._waiting.remove(ticket)
            except ValueError:
                pass
            if not ticket.future.done():
                ticket.future.cancel()
        while self._waiting and self.active < self.slots:
            self._grant(self._waiting.popleft())

    def _grant(self, ticket: Ticket) -> None:
        self.active += 1
        ticket.granted_at = time.monotonic()
        if not ticket.future.done():
            ticket.future.set_result(None)

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[Ticket]:
        """Attend sa place, la garde pendant le bloc, puis la rend (réponses sans streaming)."""
        ticket = self.join()
        try:
            await ticket.wait()
            yield ticket
        finally:
            self.leave(ticket)
