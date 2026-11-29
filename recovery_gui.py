"""Windows GUI for truncated_recovery: pick the tagger log, photo folder(s) and output folder."""
import os, queue, threading, tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
import truncated_recovery as tr


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Truncated Image Recovery")
        self.geometry("820x620")
        self.q = queue.Queue(); self.stop = threading.Event()
        self.log_path = tk.StringVar(); self.out = tk.StringVar(value=str(Path.home() / "Recovered images"))
        self.dry = tk.BooleanVar()
        f = ttk.Frame(self, padding=10); f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        ttk.Label(f, text="Tagger log file:").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.log_path).grid(row=0, column=1, sticky="ew", padx=5)
        ttk.Button(f, text="Browse…", command=self.pick_log).grid(row=0, column=2)
        ttk.Label(f, text="…or paste log text:").grid(row=1, column=0, sticky="nw")
        self.paste = scrolledtext.ScrolledText(f, height=5); self.paste.grid(row=1, column=1, columnspan=2, sticky="ew", padx=5, pady=3)
        ttk.Label(f, text="Photo folders to search:").grid(row=2, column=0, sticky="nw")
        self.roots = tk.Listbox(f, height=4); self.roots.grid(row=2, column=1, sticky="ew", padx=5)
        b = ttk.Frame(f); b.grid(row=2, column=2, sticky="n")
        ttk.Button(b, text="Add…", command=self.add_root).pack(fill="x")
        ttk.Button(b, text="Remove", command=lambda: [self.roots.delete(i) for i in reversed(self.roots.curselection())]).pack(fill="x")
        ttk.Label(f, text="Save recovered to:").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(f, textvariable=self.out).grid(row=3, column=1, sticky="ew", padx=5)
        ttk.Button(f, text="Browse…", command=lambda: self.out.set(filedialog.askdirectory() or self.out.get())).grid(row=3, column=2)
        r = ttk.Frame(f); r.grid(row=4, column=0, columnspan=3, sticky="w")
        self.go = ttk.Button(r, text="Find && recover", command=self.start); self.go.pack(side="left")
        ttk.Button(r, text="Stop", command=self.stop.set).pack(side="left", padx=5)
        ttk.Button(r, text="Open output folder", command=self.open_out).pack(side="left", padx=5)
        self.exp = ttk.Button(r, text="Export CSV…", command=self.export, state="disabled"); self.exp.pack(side="left")
        self.results = []
        ttk.Checkbutton(r, text="Dry run (analyse only)", variable=self.dry).pack(side="left", padx=10)
        self.box = scrolledtext.ScrolledText(f, state="disabled"); self.box.grid(row=5, column=0, columnspan=3, sticky="nsew", pady=6)
        f.rowconfigure(5, weight=1)
        ttk.Label(f, text="Originals are never modified.", foreground="gray").grid(row=6, column=0, columnspan=3, sticky="w")
        self.after(100, self.pump)

    def pick_log(self):
        p = filedialog.askopenfilename(filetypes=[("Text/log", "*.txt *.log"), ("All", "*.*")])
        if p: self.log_path.set(p)

    def add_root(self):
        d = filedialog.askdirectory()
        if d: self.roots.insert("end", d)

    def open_out(self):
        p = self.out.get()
        if os.path.isdir(p): os.startfile(p) if hasattr(os, "startfile") else None

    def export(self):
        p = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="recovery_map.csv", filetypes=[("CSV", "*.csv")])
        if not p: return
        try: tr.write_csv(self.results, p); messagebox.showinfo("Exported", f"Saved {p}")
        except OSError as e: messagebox.showerror("Export", f"{e}\n(Is the file open in Excel?)")

    def say(self, m): self.q.put(m)

    def pump(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m is None: self.go.state(["!disabled"]); continue
                self.box.config(state="normal"); self.box.insert("end", m + "\n"); self.box.see("end"); self.box.config(state="disabled")
        except queue.Empty: pass
        self.after(100, self.pump)

    def start(self):
        text = self.paste.get("1.0", "end")
        if self.log_path.get():
            try: text += "\n" + Path(self.log_path.get()).read_text(errors="replace")
            except OSError as e: return messagebox.showerror("Log", str(e))
        st = {}; found = tr.parse_text(text, st)
        roots = list(self.roots.get(0, "end"))
        if not found: return messagebox.showinfo("Nothing to do", "No truncated-image failures found in the log.")
        if not roots: return messagebox.showinfo("Folders", "Add at least one photo folder to search.")
        self.stop.clear(); self.go.state(["disabled"])
        self.say(f"Log: {st.get('failed_lines',0)} FAILED line(s), {st.get('truncation_lines',0)} mention truncation -> {len(found)} unique file(s). Searching…")
        def work():
            try: self.results = tr.run(found, roots, self.out.get(), self.dry.get(), self.say, self.stop.is_set); self.say("Done."); self.exp.state(["!disabled"] if self.results else ["disabled"])
            except Exception as e: self.say(f"ERROR: {e}")
            self.q.put(None)
        threading.Thread(target=work, daemon=True).start()


if __name__ == "__main__":
    App().mainloop()
