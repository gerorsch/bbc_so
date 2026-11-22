"""Relógio do sistema simulado (tempo lógico em milissegundos desde o boot).

Cada referência à memória feita por um processo avança o relógio em 1 tick (1 ms).
É a base de tempo do LRU ("não é usada há 45 ms"), da fila FIFO e dos relatórios
periódicos; na Etapa 5 servirá também ao escalonador de processos.
"""


class Clock:
    TICK_MS = 1

    def __init__(self):
        self.now = 0

    def tick(self, ticks: int = 1) -> int:
        self.now += ticks * self.TICK_MS
        return self.now
