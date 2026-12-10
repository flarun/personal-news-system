from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from newsbriefing.config import (
    ConfigurationError,
    initialize_config,
    load_config,
    load_key_file,
)
from newsbriefing.reports import newest_report, open_file
from newsbriefing.service import BriefingResult, generate_briefing
from newsbriefing.summarizers import SummaryError


class BriefingWindow:
    def __init__(self, root: tk.Tk, config_path: Path) -> None:
        self.root = root
        self.config_path = config_path.expanduser().resolve()
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.running = False

        root.title("Personal News Briefing")
        root.minsize(560, 360)
        root.geometry("700x440")
        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Personal News Briefing", font=("TkDefaultFont", 16, "bold")).pack(
            anchor="w"
        )
        ttk.Label(
            frame,
            text=f"Interests and feeds are read from:\n{self.config_path}",
            wraplength=650,
        ).pack(anchor="w", pady=(8, 14))

        buttons = ttk.Frame(frame)
        buttons.pack(anchor="w", pady=(0, 12))
        self.generate_button = ttk.Button(buttons, text="Generate briefing", command=self.generate)
        self.generate_button.pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Edit config", command=self.edit_config).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(buttons, text="Open latest report", command=self.open_latest).pack(side="left")

        self.status = tk.StringVar(value="Ready")
        ttk.Label(frame, textvariable=self.status).pack(anchor="w", pady=(0, 8))
        self.log = tk.Text(frame, height=14, wrap="word", state="disabled")
        self.log.pack(fill="both", expand=True)
        self.root.after(100, self.poll_events)

    def append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def edit_config(self) -> None:
        try:
            if not self.config_path.exists():
                initialize_config(self.config_path)
            open_file(self.config_path)
            self.status.set("Opened the TOML config in your default editor.")
        except (ConfigurationError, OSError) as exc:
            messagebox.showerror("Could not open config", str(exc), parent=self.root)

    def open_latest(self) -> None:
        try:
            config = load_config(self.config_path)
            path = newest_report(config.settings.output_dir)
            if path is None:
                self.status.set("No report exists yet. Generate one first.")
                return
            open_file(path)
            self.status.set(f"Opened {path}")
        except (ConfigurationError, OSError) as exc:
            messagebox.showerror("Could not open report", str(exc), parent=self.root)

    def generate(self) -> None:
        if self.running:
            return
        self.running = True
        self.generate_button.configure(state="disabled")
        self.status.set("Generating...")
        self.append_log("Starting briefing generation.")
        threading.Thread(target=self._generate_worker, daemon=True).start()

    def _generate_worker(self) -> None:
        try:
            load_key_file()
            config = load_config(self.config_path)
            result = generate_briefing(config, progress=lambda message: self.events.put(("log", message)))
        except (ConfigurationError, OSError, SummaryError, ValueError, RuntimeError) as exc:
            self.events.put(("error", exc))
        else:
            self.events.put(("result", result))

    def poll_events(self) -> None:
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.append_log(str(value))
            elif kind == "error":
                self.running = False
                self.generate_button.configure(state="normal")
                self.status.set("Generation failed.")
                self.append_log(f"ERROR: {value}")
                messagebox.showerror("Briefing failed", str(value), parent=self.root)
            elif kind == "result":
                result = value
                if not isinstance(result, BriefingResult):
                    continue
                self.running = False
                self.generate_button.configure(state="normal")
                self.status.set(f"Finished: {result.html_path}")
                for warning in result.warnings:
                    self.append_log(f"Warning: {warning}")
                path = result.pdf_path or result.html_path
                try:
                    open_file(path)
                except OSError as exc:
                    self.append_log(f"Could not open report: {exc}")
                    messagebox.showwarning("Report created", str(exc), parent=self.root)
        self.root.after(100, self.poll_events)


def run_gui(config_path: Path) -> None:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise OSError(
            "The desktop interface could not start. Check that Tkinter and a display are available."
        ) from exc
    BriefingWindow(root, config_path)
    root.mainloop()
