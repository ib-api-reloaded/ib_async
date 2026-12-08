from __future__ import annotations

import tkinter as tk

from ib_async import IB, util

# every contract class, for eval() of the contract the user types
from ib_async.contract import *  # noqa: F403

util.patchAsyncio()


class TkApp:
    """
    Example of integrating with Tkinter.
    """

    def __init__(self) -> None:
        self.ib = IB().connect()
        self.root = tk.Tk()
        self.root.protocol("WM_DELETE_WINDOW", self._onDeleteWindow)
        self.entry = tk.Entry(self.root, width=50)
        self.entry.insert(0, "Stock('TSLA', 'SMART', 'USD')")
        self.entry.grid()
        self.button = tk.Button(
            self.root, text="Get details", command=self.onButtonClick
        )
        self.button.grid()
        self.text = tk.Text(self.root)
        self.text.grid()
        self.loop = util.getLoop()

    def onButtonClick(self) -> None:
        contract = eval(self.entry.get())
        cds = self.ib.reqContractDetails(contract)
        self.text.delete(1.0, tk.END)
        self.text.insert(tk.END, str(cds))

    def run(self) -> None:
        self._onTimeout()
        self.loop.run_forever()

    def _onTimeout(self) -> None:
        self.root.update()
        self.loop.call_later(0.03, self._onTimeout)

    def _onDeleteWindow(self) -> None:
        self.loop.stop()


app = TkApp()
app.run()
