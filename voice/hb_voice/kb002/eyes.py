"""The `look` of the dispatcher on top of the worker of counting.py (T035). One question, one grant, one picture.

`capture()` is a coroutine that takes one new picture and returns (frame, taken): a frame of counting.py and the ledger's clock
at the moment of the picture. Nothing here waits in a way that would hold up the event loop, so an interruption is heard meanwhile.
"""
import asyncio

KINDS = {"người": "people", "ngón": "fingers", "số": "number"}


class Eyes:
    def __init__(self, worker, capture, *, budget_s=1.8, poll_s=.004):
        self.worker, self.capture, self.budget_s, self.poll_s = worker, capture, budget_s, poll_s

    async def __call__(self, ledger, unit, grant):
        """The evidence that the ledger accepted, or None. Raises when there is no right to look or the camera broke."""
        frame_id = "f" + grant
        ledger.ask("camera", "observation", budget_s=self.budget_s, grant=grant, frame=frame_id, keep=False)  # before the picture
        if not ledger.allows(grant, "capture"):
            raise PermissionError("capture")
        frame, taken = await self.capture()
        link = self.worker.submit(ledger, KINDS[unit], grant, frame_id, frame, taken, budget_s=self.budget_s)
        del frame
        try:
            while True:
                waiting = self.worker.waits_for(link.request)
                for e in self.worker.collect(ledger):
                    if e.link.request == link.request:
                        return e
                if not waiting:  # answered, and the ledger refused it
                    return None
                await asyncio.sleep(self.poll_s)
        except asyncio.CancelledError:
            self.worker.cancel(link.request)
            raise
