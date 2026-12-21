"""Stand-in for the analytics service (roadmap 6.1) on a computer without NumPy: the tab says so, nothing else breaks."""
from ..services import ApiError

WHY = "insights need NumPy (pip install numpy scikit-learn) on the platform computer"


class AnalyticsUnavailable:
    def __init__(self, store, platform=None):
        self.store, self.platform = store, platform
        self.insights, self.forecasts, self.last_run = {}, {}, {}

    async def load(self) -> None:
        return None

    def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def list(self, state=None, use_case=None) -> dict:
        return {"insights": [], "open": 0, "judged": 0, "confirmed": 0, "live_precision": None, "last_run": {}, "unavailable": WHY}

    def view_settings(self) -> dict:
        return {"enabled": False, "models": {}, "promote": [], "ml_available": False, "last_run": {}, "unavailable": WHY}

    def get(self, iid):
        raise ApiError(404, "NOT_FOUND", f"no insight {iid}")

    async def backtest(self):
        return None

    async def _no(self, *a, **k):
        raise ApiError(503, "UNAVAILABLE", WHY)

    run = save_settings = feedback = series = save_backtest = _no
