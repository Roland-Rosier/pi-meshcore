# Scheduler Patterns

## Overview

The `Scheduler` (`src/pi_lora/framework/scheduler.py`) coordinates timer tasks, idle pacing, and interrupt handling for LoRa radio modules. This document captures the hardened patterns that evolved through Plans 4-38.

---

### Plan-5 Opt-in Model (Behavior Change)

> Plan-5: scheduler registration flipped from opt-out (timer/idle ON by default) to opt-in (OFF by default). Timer/IDLE events are only emitted to modules that explicitly opt in via `SchedulerRegistration`.

- `module_manager.load_from_config()` now calls `scheduler.register_module(module, timer_interval=None, idle_enabled=False, ...)`.
- `TimerScheduler.register_module()` treats `interval=None` as "no timer task" (opt-in); `default_interval` is retained as a parameter for API compatibility but is unused — there is **no** fallback to `self._default_interval`.
- `IdlePacer.enable_idle()` is only invoked for modules that set `idle_enabled=True`.
- Operational states opt in by reading the scheduler from the Blackboard and calling `set_timer_interval()`/`set_idle_enabled()`.

#### SchedulerRegistration Protocol Usage

```python
# Plan-5: states access the scheduler via the Blackboard key
# '_scheduler_registration' and opt in via set_timer_interval()/set_idle_enabled().
from pi_lora.framework.scheduler import SchedulerRegistration

state: Rfm9xSx127xMode = self.current_state_instance
sched: SchedulerRegistration | None = blackboard.get("_scheduler_registration")
if sched is not None:
    sched.set_timer_interval(interval_seconds=30.0)  # opt-in TIMER
    sched.set_idle_enabled(True)                     # opt-in IDLE
```

- The scheduler is stored on the module's Blackboard under key `'_scheduler_registration'` by `Rfm9xSx127xModule.set_scheduler_registration()`.
- Access is via `blackboard.get("_scheduler_registration")` — never a direct scheduler reference on the mode.
- `SchedulerRegistration` is `@runtime_checkable`, so `isinstance(obj, SchedulerRegistration)` guards the access safely.

**Why**: Opt-out defaulted every module into a periodic timer and idle pacing, which violates EU LoRa transmitter duty-cycle rules. Opt-in makes timer/idle a per-state decision, so inert transitional states (ResetState, UnknownState, etc.) never receive TIMER/IDLE events.

---

## Core Components

### 1. TimerScheduler — Periodic Tasks with Backoff

```python
class TimerScheduler:
    """Manages periodic timer tasks for registered modules."""

    def __init__(self, default_interval: float = 1.0) -> None:
        # default_interval retained for API compatibility but no longer used.
        # Opt-in semantics: modules must explicitly set an interval to receive TIMER events.
        self._intervals: dict[Rfm9xSx127xModule, float] = {}
        self._failure_counts: dict[Rfm9xSx127xModule, int] = {}
        self._last_failure_log: dict[Rfm9xSx127xModule, float] = {}
        self._tasks: dict[Rfm9xSx127xModule, asyncio.Task[None]] = {}
        self._registered: set[Rfm9xSx127xModule] = set()
        self._running = False
        self._generation: int = 0  # For race-free opt-out/opt-in (Plan-7 Issue 12)

    def register_module(self, module: Rfm9xSx127xModule, interval: float | None = None) -> None:
        """Register module with optional custom interval (opt-in; None = no timer)."""
        if interval is not None:
            self._intervals[module] = interval
        self._registered.add(module)
        if self._running and interval is not None and module not in self._tasks:
            gen = self._generation
            self._tasks[module] = asyncio.create_task(self._timer_task(module, gen))

    def set_interval(self, module: Rfm9xSx127xModule, interval: float | None) -> None:
        """Set/opt-in/opt-out an interval. Sync. Raises if module not registered (Issue 14)."""
        if module not in self._registered:
            raise ValueError(f"Module {module} not registered with TimerScheduler")
        if interval is None:
            # Opt-out: bump generation to invalidate any running task, then cancel it.
            self._generation += 1
            self._intervals.pop(module, None)
            task = self._tasks.pop(module, None)
            if task is not None and not task.done():
                task.cancel()  # sync: the task checks generation at its loop top
        else:
            self._intervals[module] = interval
            if self._running and module not in self._tasks:
                gen = self._generation
                self._tasks[module] = asyncio.create_task(self._timer_task(module, gen))

    async def _timer_task(self, module: Rfm9xSx127xModule, generation: int) -> None:
        """Timer task with exponential backoff; exits if generation is stale (Issue 12)."""
        while self._running and module in self._intervals:
            if self._generation != generation:
                break  # stale generation — a new interval was set, this task is invalidated
            interval = self._intervals[module]
            await self._do_tick(module, interval)
```

**Note:** The code block above now reflects the live implementation. The current implementation uses `self._intervals: dict[Rfm9xSx127xModule, float]` (not `_modules`) and `self._registered: set[Rfm9xSx127xModule]`, plus a `_generation: int` counter for race-free opt-out/opt-in (Plan-7 Issue 12). `register_module(module, interval)` stores the interval only when `interval is not None` and creates a task only when `interval is not None` and the scheduler is running. `set_interval(module, None)` opt-outs by bumping `_generation`, popping the module from `_intervals`, and cancelling its task. `set_interval(module, interval)` opt-ins and stores the interval under the current generation. `set_interval` raises `ValueError(f"Module {module} not registered with TimerScheduler")` for an unregistered module (Issue 14). `_timer_task(module, generation)` loops only while `module in self._intervals` and breaks at its loop top when `self._generation != generation` (stale generation → task invalidated).

### 1b. TimerScheduler Opt-In Task Management (Plan-6)

**Root cause bug:** In the pre-Plan-6 design, `register_module(module, interval=None)` added the module to `_registered` but not `_intervals`, and the timer task looped on `self._running` while computing the interval via `_intervals.get(module) or _default_interval`. An unregistered/`None` interval therefore fell back to `_default_interval` (1.0s), so opted-out modules kept posting TIMER events — reintroducing unbounded error spam and delivering TIMER events to transitional states (e.g. `ResetState`) that don't handle them, raising `NotImplementedError`. Plan-7 reworks this with opt-in semantics: no `_default_interval` fallback (the parameter is retained for API compatibility but unused), and a `_generation` counter provides race-free opt-out/opt-in (Issue 12).

**Fix (opt-in semantics):**
1. `register_module` gates task creation on `interval is not None` — no task is created for `None` intervals.
2. `set_interval(module, None)` removes the module from `_intervals` first, then cancels the task.
3. `_timer_task(module, generation)` loops only while `module in self._intervals` and breaks at its loop top when `self._generation != generation` — an opted-out module stops posting TIMER events (opt-in semantics: no `_default_interval` fallback; the parameter is retained but unused).
4. `Scheduler.set_timer_interval(module, None)` / `set_idle_enabled(module, False)` call `module.drain_event_queue(EventType.TIMER / EventType.IDLE)` after the scheduler component updates, draining any events already queued so they are not delivered to the new state.

**Ordering (race-free):** remove from `_intervals` → cancel task → sync drain. The task's loop condition fails at its next await point before the next tick, so no stray TIMER event is posted between the `_intervals` pop and the task cancellation.

**Regeneration prevention:** the semgrep rule `timerscheduler-opt-in` (`.semgrep/rules/timerscheduler-opt-in.yaml`) flags the unguarded `if self._running and module not in self._tasks:` task-creation pattern without the `interval is not None` guard, preventing reintroduction of the fallback.

---

### 2. IdlePacer — Rate-Limited Idle Events

```python
class IdlePacer:
    """Sends IDLE events to modules at a configurable minimum interval."""
    
    def __init__(self, min_interval: float = 0.01) -> None:  # 10ms default (Plan-4 Phase 4)
        self._idle_enabled_modules: set[Rfm9xSx127xModule] = set()
        self._failure_count: dict[Rfm9xSx127xModule, int] = {}
        self._backoff_until: dict[Rfm9xSx127xModule, float] = {}
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._min_interval = min_interval
    
    def enable_idle(self, module: Rfm9xSx127xModule) -> None:
        self._idle_enabled_modules.add(module)
    
    def disable_idle(self, module: Rfm9xSx127xModule) -> None:
        self._idle_enabled_modules.discard(module)
        self._failure_count.pop(module, None)
        self._backoff_until.pop(module, None)
    
    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._idle_task())
    
    async def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
    
    async def _idle_task(self) -> None:
        while self._running:
            now = time.monotonic()
            served_this_iteration: bool = False
            for module in self._idle_enabled_modules:
                # Skip a module still inside its backoff window.
                if module in self._backoff_until and now < self._backoff_until[module]:
                    continue
                try:
                    await module.event_queue.put(ModuleEvent(EventType.IDLE))
                    served_this_iteration = True
                    # Success — reset failure count and drop any active backoff.
                    self._failure_count[module] = 0
                    if module in self._backoff_until:
                        del self._backoff_until[module]
                except asyncio.QueueFull:
                    # Failure — exponential backoff applied unconditionally from
                    # failure 1: delay = min(2 ** count, 60.0) (2s->4s->8s->16s->
                    # 32s->60s cap). Mirrors TimerScheduler's canonical pattern.
                    count = self._failure_count.get(module, 0) + 1
                    self._failure_count[module] = count
                    delay: float = min(2 ** count, 60.0)
                    self._backoff_until[module] = now + delay
                    logger.warning(
                        "IdlePacer queue full for module %s, backoff=%s",
                        module,
                        delay,
                    )
            # Wakeup selection: extend the sleep to the earliest backoff expiry
            # only when ALL enabled modules are in backoff, preserving the
            # min_interval floor whenever any module is served.
            if not self._idle_enabled_modules or served_this_iteration:
                await asyncio.sleep(self._min_interval)
            elif self._backoff_until:
                await asyncio.sleep(max(0.0, min(self._backoff_until.values()) - now))
            else:
                await asyncio.sleep(self._min_interval)
```

**Single canonical backoff pattern (PLAN-29 FIX, Issue 4):** `TimerScheduler._do_tick` and `IdlePacer._idle_task` share ONE exponential backoff formula — `min(2 ** count, 60.0)`, applied unconditionally from failure 1, sequence `2s -> 4s -> 8s -> 16s -> 32s -> 60s` cap. A successful delivery resets the failure count to 0, restarting the curve at `2 ** 1 = 2s`. The old `IdlePacer` 5-failure grace period (`if count > 5: delay = min(0.1 * (2 ** (count - 5)), 60.0)`) was removed because it contradicted the "mirrors TimerScheduler" comment and diverged from the canonical pattern. Both schedulers now back off identically.

---

### 3. InterruptBridge — GPIO Interrupt Handling

```python
class InterruptBridge:
    """Bridges GPIO interrupts to module event queues."""
    
    def __init__(self) -> None:
        self._interrupt_map: dict[int, Rfm9xSx127xModule] = {}  # gpio_pin -> module
        self._trigger_queue: asyncio.Queue[int] = asyncio.Queue(maxsize=10000)  # Plan-11 fix 1.6
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._drain_task: asyncio.Task[None] | None = None
        self._producer_queue: list[int] = []
        self._trigger_lock = threading.RLock()  # Plan-38 Fix 6
        self._loop: asyncio.AbstractEventLoop | None = None
    
    def register_interrupt(self, gpio_pin: int, module: Rfm9xSx127xModule) -> None:
        """Register GPIO pin to module mapping."""
        self._interrupt_map[gpio_pin] = module
    
    def unregister_interrupt(self, gpio_pin: int) -> None:
        self._interrupt_map.pop(gpio_pin, None)
    
    def trigger_interrupt(self, gpio_pin: int) -> None:
        """Called by GPIO driver when interrupt fires (thread-safe)."""
        with self._trigger_lock:
            if self._running:
                try:
                    self._trigger_queue.put_nowait(gpio_pin)
                except asyncio.QueueFull:
                    # DROP OLDEST — make room for newest (Plan-11 fix 1.6)
                    try:
                        self._trigger_queue.get_nowait()
                        self._trigger_queue.put_nowait(gpio_pin)
                    except asyncio.QueueEmpty:
                        pass
    
    async def start(self) -> None:
        self._running = True
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._interrupt_task())
        self._drain_task = asyncio.create_task(self._drain_sync_queue())
    
    async def stop(self) -> None:
        # Plan-38 Fix 6: ACQUIRE LOCK FIRST to prevent race window
        with self._trigger_lock:
            self._running = False
            self._loop = None
        # Now safe to cancel — no new interrupts can be processed
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._drain_task and not self._drain_task.done():
            self._drain_task.cancel()
            await asyncio.gather(self._drain_task, return_exceptions=True)
    
    async def _interrupt_task(self) -> None:
        """Process interrupts from trigger_queue."""
        while self._running:
            try:
                gpio_pin = await self._trigger_queue.get()
                if not self._running:
                    break
                module = self._interrupt_map.get(gpio_pin)
                if module:
                    await module.event_queue.put(
                        ModuleEvent(EventType.INTERRUPT, InterruptEvent(gpio_pin))
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("InterruptBridge task error")
    
    async def _drain_sync_queue(self) -> None:
        """Drain thread-safe producer queue (for GPIO driver callback)."""
        while self._running:
            with self._trigger_lock:
                while self._producer_queue:
                    gpio_pin = self._producer_queue.pop(0)
                    try:
                        self._trigger_queue.put_nowait(gpio_pin)
                    except asyncio.QueueFull:
                        pass
            await asyncio.sleep(0.001)  # Plan-14 finding 8.17 — known busy-wait
```

---

## Key Patterns

### Pattern 1: Task Creation Only When Running

```python
def register_module(self, module: Rfm9xSx127xModule, interval: float | None = None) -> None:
    self._modules[module] = interval
    if self._running:  # Only create task if scheduler already started
        self._create_task(module)
```

**Why**: Prevents orphan tasks if module registered before `start()`.

---

### Pattern 2: Failure Count Cleanup on Unregister

```python
def unregister_module(self, module: Rfm9xSx127xModule) -> None:
    task = self._tasks.pop(module, None)
    if task and not task.done():
        task.cancel()
    self._modules.pop(module, None)
    # MEMORY LEAK FIX (Plan-14 finding 8.15)
    self._failure_counts.pop(module, None)
```

**Why**: Without cleanup, `_failure_counts` grows indefinitely with stale module references.

---

### Pattern 3: Backoff Applied Unconditionally

```python
# Plan-11 fix 1.5: Backoff NOT conditional on custom interval
# WRONG: if interval is not None: backoff...
# CORRECT: Always apply backoff
# Backoff sequence: 2s -> 4s -> 8s -> 16s -> 32s -> 60s cap
backoff_interval = min(2 ** count, 60.0)
```

**Why**: Default interval failures were silently ignored before fix.

---

### Pattern 4: Bounded Queue with Drop-Oldest

```python
def trigger_interrupt(self, gpio_pin: int) -> None:
    with self._trigger_lock:
        if self._running:
            try:
                self._trigger_queue.put_nowait(gpio_pin)
            except asyncio.QueueFull:
                # Drop oldest to make room for newest (OOM protection)
                try:
                    self._trigger_queue.get_nowait()
                    self._trigger_queue.put_nowait(gpio_pin)
                except asyncio.QueueEmpty:
                    pass
```

**Why**: Unbounded queue → OOM risk from malicious/buggy GPIO driver.

---

### Pattern 5: Lock Ordering for Stop Race (Plan-38 Fix 6)

```python
async def stop(self) -> None:
    # ACQUIRE LOCK FIRST — prevents new interrupts during shutdown
    with self._trigger_lock:
        self._running = False
        self._loop = None
    # Now safe to cancel — no new interrupts can be processed
    if self._task and not self._task.done():
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
```

**Why**: Previous code set `_running=False` THEN awaited cancellation THEN acquired lock. During the window, `trigger_interrupt()` could fire and contend.

---

### Pattern 6: Rate-Limited Idle (Not CPU Spin)

```python
# Plan-4 Phase 4 fix: was sleep(0) → 100% CPU
async def _idle_task(self) -> None:
    while self._running:
        await asyncio.sleep(self._min_interval)  # 10ms default
        ...
```

**Why**: `sleep(0)` yields but re-queues instantly → busy spin.

---

## Anti-Patterns to Avoid

| Anti-Pattern | Problem | Fix |
|--------------|---------|-----|
| `asyncio.sleep(0)` in loop | 100% CPU | Use `min_interval` (default 0.01s) |
| Unbounded `asyncio.Queue()` | OOM risk | `maxsize=10000` + drop-oldest |
| Backoff only for custom intervals | Default interval failures ignored | Always apply backoff |
| Backoff only after 5 failures | IdlePacer diverges from TimerScheduler | Use `min(2 ** count, 60.0)` from failure 1 |
| `_failure_counts` not cleaned | Memory leak | Pop on `unregister_module()` |
| Stop: set flag → cancel → lock | Race window | Lock FIRST, then flag, then cancel |
| No try/except on `put()` | Task crashes on full queue | Wrap each `put()` in try/except |

---

## Validation Rules

### Semgrep Rules

```yaml
# .semgrep/rules/custom/scheduler_guard.yaml

rules:
  - id: scheduler-sleep-zero
    pattern: await asyncio.sleep(0)
    message: "sleep(0) in loop causes CPU spin — use min_interval (Plan-4 Phase 4)"
    severity: ERROR

  - id: scheduler-unbounded-queue
    pattern: asyncio.Queue()
    message: "Unbounded queue — OOM risk. Use maxsize=10000 (Plan-11 fix 1.6)"
    severity: ERROR

  - id: scheduler-backoff-conditional
    pattern: |
      if interval is not None:
        backoff = ...
    message: "Backoff conditional on interval — apply always (Plan-11 fix 1.5)"
    severity: ERROR

  - id: scheduler-failure-counts-not-cleaned
    pattern: |
      def unregister_module(self, $M):
        ...
        self._modules.pop($M)
    message: "unregister_module missing _failure_counts cleanup — memory leak (Plan-14)"
    severity: ERROR

  - id: interruptbridge-stop-race
    pattern: |
      async def stop(self):
        self._running = False
        ...
        with self._trigger_lock:
    message: "Stop sets _running=False before acquiring lock — race window (Plan-38 Fix 6)"
    severity: ERROR
```

### Must-Pass Tests

```bash
uv run pytest tests/framework/test_scheduler.py -v
uv run pytest tests/framework/test_interrupt_bridge_atomic_drop.py -v
uv run pytest tests/framework/test_interrupt_bridge_threadsafe.py -v
```

---

## Related Files

- `src/pi_lora/framework/scheduler.py` — Main implementation
- `tests/framework/test_scheduler.py` — Unit tests
- `tests/framework/test_interrupt_bridge_atomic_drop.py` — Queue drop tests
- `tests/framework/test_interrupt_bridge_threadsafe.py` — Thread safety tests
- `docs/patterns/exception_handling.md` — Exception patterns used

---

## Anti-Regression Notes

1. **Never revert to `sleep(0)`** — Plan-4 fixed this, re-added in Plan-13, fixed again
2. **Always use bounded queues** — OOM is a security issue
3. **Backoff is unconditional** — Plan-11 proved conditional backoff loses failures
4. **Cleanup tracking dicts** — Memory leaks are hard to detect in tests
5. **Lock ordering in stop()** — Plan-38 proved the race window is real
6. **Single canonical backoff** — TimerScheduler and IdlePacer MUST both use `min(2 ** count, 60.0)` applied from failure 1 with a 60s cap (Plan-29 Issue 4). The old 5-failure grace period in IdlePacer diverged from TimerScheduler and was removed.