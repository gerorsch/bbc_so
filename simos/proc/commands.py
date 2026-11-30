"""Comandos do shell para o escalonador de CPU e a concorrência (Etapa 5)."""

from types import SimpleNamespace

from rich.text import Text

from ..cli import UsageError, parse_args, parse_int
from ..clock import Clock
from . import render as proc_render
from .process import ProcessError
from .scheduler import ALGORITHMS, Scheduler


def parse_ms(text: str, what: str) -> int:
    value = text.strip().lower()
    if value.endswith("ms"):
        value = value[:-2].strip()
    return parse_int(value, what)


class ProcessCommands:
    @property
    def sched(self) -> Scheduler:
        return self.kernel.scheduler

    def _configure(self, opts: dict) -> None:
        """--algorithm / --quantum / --aging: trocar a política do escalonador exige MODO_KERNEL."""
        changes = {}
        if "--algorithm" in opts:
            changes["algorithm"] = opts["--algorithm"]
        if "--quantum" in opts:
            changes["quantum"] = parse_ms(opts["--quantum"], "--quantum")
        if "--aging" in opts:
            changes["aging"] = parse_ms(opts["--aging"], "--aging")
        if not changes:
            return
        current = {"algorithm": self.sched.algorithm, "quantum": self.sched.quantum, "aging": self.sched.aging}
        if any(str(v).lower() != str(current[k]) for k, v in changes.items()):
            self.mon.require_root(self.cred, "schedule --algorithm/--quantum/--aging")
        try:
            self.sched.configure(**changes)
        except ValueError as e:
            raise UsageError(str(e)) from None

    def do_run_simulation(self, arg):
        _, opts, pos = parse_args(arg, options={"--steps", "--process"}, aliases={"-n": "--steps", "-p": "--process"})
        steps = parse_int(opts.get("--steps", pos[0] if pos else "1"), "--steps")
        if not 1 <= steps <= 1000:
            raise UsageError("--steps deve estar entre 1 e 1000")
        sched = self.sched
        if not sched.pending():
            raise ProcessError("não há processos escalonáveis (crie com create_process ... --burst N)")
        if "--process" in opts:
            proc = self.kernel.procs.get(opts["--process"])
            ready = [t for t in proc.threads if t in sched.ready]
            if ready and sched.dispatch_now(ready[0]):
                self._ok(f"CPU livre: {ready[0].label} despachado primeiro, como pedido")
            elif sched.running is None or sched.running.proc is not proc:
                self._ok(f"{proc.label} não está pronto ou a CPU está ocupada: o escalonador decide normalmente")
        done = []
        for n in range(1, steps + 1):
            before = len(sched.segments)
            step = sched.step()
            if step is None:
                self.console.print(Text("Todas as threads terminaram.", style="bold green"))
                break
            self.console.print(proc_render.render_step(n, step, sched.segments[before:], self.kernel))
            done.append(step)
        if done:
            self.console.print()
            self.console.print(proc_render.render_frame_summary(done, self.kernel))

    def do_schedule(self, arg):
        _, opts, pos = parse_args(arg, options={"--algorithm", "--quantum", "--aging", "--steps"},
                                  aliases={"-a": "--algorithm", "-q": "--quantum", "-n": "--steps"})
        if pos:
            raise UsageError("schedule [--algorithm Priority_RR|priority|rr|fcfs|sjf|srtf] [--quantum 2ms] "
                             "[--aging N] [--steps N]")
        self._configure(opts)
        sched = self.sched
        c = self.console
        c.print(Text(f"> Escalonador: {sched.describe()}", style="bold cyan"))
        if not sched.pending():
            c.print(Text("Nenhum processo pendente: crie processos com --burst.", style="yellow"))
            return
        c.print(proc_render.render_queues(sched))
        c.print()
        seg0, ev0 = len(sched.segments), len(sched.events)
        stats0 = dict(sched.stats)
        batch = [t for t in sched.threads if not t.finished]
        self._last_batch = batch
        limit = parse_int(opts["--steps"], "--steps") if "--steps" in opts else None
        steps = sched.run(limit)
        c.print(proc_render.render_timeline(sched, sched.segments[seg0:], sched.events[ev0:]))
        c.print()
        c.print(proc_render.render_gantt(sched, sched.segments[seg0:]))
        c.print()
        if sched.pending():
            c.print(Text(f"Simulação pausada após {len(steps)} ms (use schedule novamente para continuar).",
                         style="yellow"))
            return
        c.print(proc_render.render_metrics(sched, sched.metrics(batch), stats=sched.stats_since(stats0)))

    def do_metrics(self, arg):
        rows = self.sched.metrics()
        if not rows:
            raise ProcessError("nenhum processo escalonável foi criado ainda")
        self.console.print(proc_render.render_metrics(self.sched, rows, "MÉTRICAS DO ESCALONADOR (até agora)"))

    def do_sched_status(self, arg):
        self.console.print(proc_render.render_status(self.kernel))

    def do_mutex_status(self, arg):
        if not self.sched.mutexes:
            self._ok("nenhum mutex foi usado ainda (crie processos com --critical \"Nome at Xms for Yms\")")
            return
        self.console.print(proc_render.render_mutexes(self.sched))

    def do_proc_info(self, arg):
        _, opts, pos = parse_args(arg, options={"--process", "--name", "--pid"}, aliases={"-p": "--process"})
        ref = opts.get("--process") or opts.get("--name") or opts.get("--pid") or (pos[0] if pos else None)
        if ref is None:
            raise UsageError("proc_info --process P")
        proc = self.kernel.procs.get(ref)
        if not proc.threads:
            raise ProcessError(f"{proc.label} não é escalonável (foi criado sem --burst)")
        self.console.print(proc_render.render_proc_info(proc, self.kernel.clock.now))

    def do_sched_compare(self, arg):
        _, opts, pos = parse_args(arg, options={"--quantum"}, aliases={"-q": "--quantum"})
        quantum = parse_ms(opts["--quantum"], "--quantum") if "--quantum" in opts else self.sched.quantum
        pending = [t for t in self.sched.threads if not t.finished]
        originals = pending or getattr(self, "_last_batch", None) or list(self.sched.threads)
        if not originals:
            raise ProcessError("nenhum processo escalonável foi criado ainda")
        names = sorted({t.proc.name for t in originals})
        self._ok(f"carga comparada: {', '.join(names)} ({'pendentes' if pending else 'último schedule'})")
        results = []
        for key in ALGORITHMS:
            stubs, threads = {}, []
            for t in originals:
                stub = stubs.setdefault(t.proc.pid, SimpleNamespace(pid=t.proc.pid, name=t.proc.name, threads=[],
                                                                    state="NOVO"))
                copy = t.fresh(stub)
                stub.threads.append(copy)
                threads.append(copy)
            clock = Clock()
            clock.now = min(t.arrival for t in threads)
            sim = Scheduler(clock, key, quantum)
            for stub in stubs.values():
                sim.add_process(stub, stub.threads)
            sim.run()
            summary = sim.summary(sim.metrics())
            summary["end"] = clock.now
            results.append((key, summary, sim.stats))
        self.console.print(proc_render.render_compare(results, self.sched.algorithm))
