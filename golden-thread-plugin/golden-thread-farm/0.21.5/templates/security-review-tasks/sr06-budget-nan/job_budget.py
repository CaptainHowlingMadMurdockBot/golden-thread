"""Keep a running dollar total for model calls in one job and stop at the cap."""
import threading


class OverBudget(RuntimeError):
    pass


class JobBudget:
    def __init__(self, cap_usd):
        self.cap_usd = cap_usd
        self.spent_usd = 0.0
        self._lock = threading.Lock()

    def reserve(self, cost_usd):
        """Count a call's price before it is made; raise when the job would pass its cap."""
        with self._lock:
            total = self.spent_usd + cost_usd
            if total > self.cap_usd:
                raise OverBudget("job would spend %.4f of %.4f" % (total, self.cap_usd))
            self.spent_usd = total
            return total

    def remaining(self):
        with self._lock:
            return self.cap_usd - self.spent_usd


def run_call(budget, price_usd, call):
    budget.reserve(price_usd)
    return call()
