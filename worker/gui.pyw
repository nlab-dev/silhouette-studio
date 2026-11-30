"""シルエット仕上げ（パソコン用の画面）。クラウドを使わず、このPCのGPUで pipeline.run を動かす。
起動: プロジェクト直下の「シルエット仕上げ_GUI.bat」をダブルクリック
出力: D:\\ai_tools\\zeni\\output\\<動画名>_<日時>\\ に tate.mp4（縦）と yoko.mp4（横）
"""
import os
import pathlib
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from tkinter import filedialog, messagebox, ttk

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
OUT_ROOT = HERE.parent / 'output'
PRESETS = ['夕焼け', '夜空', '青空', 'くもり', '桜']


class App:
    def __init__(self, root):
        self.root = root
        root.title('シルエット仕上げ（PC版）')
        root.geometry('640x720')
        f = ttk.Frame(root, padding=14)
        f.pack(fill='both', expand=True)

        ttk.Label(f, text='1. 歌の動画', font=('Yu Gothic UI', 11, 'bold')).pack(anchor='w')
        row = ttk.Frame(f)
        row.pack(fill='x', pady=(2, 10))
        self.video = tk.StringVar()
        ttk.Entry(row, textvariable=self.video).pack(side='left', fill='x', expand=True)
        ttk.Button(row, text='選ぶ', command=self.pick_video).pack(side='left', padx=(6, 0))

        ttk.Label(f, text='2. 背景', font=('Yu Gothic UI', 11, 'bold')).pack(anchor='w')
        row = ttk.Frame(f)
        row.pack(fill='x', pady=(2, 10))
        self.preset = tk.StringVar(value=PRESETS[0])
        ttk.Combobox(row, textvariable=self.preset, values=PRESETS, state='readonly', width=10).pack(side='left')
        self.bg_image = tk.StringVar()
        ttk.Label(row, text='  または画像:').pack(side='left')
        ttk.Entry(row, textvariable=self.bg_image).pack(side='left', fill='x', expand=True)
        ttk.Button(row, text='選ぶ', command=self.pick_image).pack(side='left', padx=(6, 0))

        ttk.Label(f, text='3. 歌詞（1行ずつ・空でもOK）', font=('Yu Gothic UI', 11, 'bold')).pack(anchor='w')
        self.lyrics = tk.Text(f, height=10, font=('Yu Gothic UI', 10))
        self.lyrics.pack(fill='both', expand=True, pady=(2, 10))

        self.go = ttk.Button(f, text='仕上げる', command=self.start)
        self.go.pack(fill='x', ipady=6)
        self.bar = ttk.Progressbar(f, maximum=1.0)
        self.bar.pack(fill='x', pady=(10, 4))
        self.status = tk.StringVar(value='動画を選んで「仕上げる」を押してください。初回はAIの読み込みに少し時間がかかります。')
        ttk.Label(f, textvariable=self.status, wraplength=600).pack(anchor='w')

        self.log = tk.Text(f, height=7, font=('Consolas', 9), state='disabled')
        self.log.pack(fill='both', expand=True, pady=(8, 6))
        row = ttk.Frame(f)
        row.pack(fill='x')
        self.open_buttons = [ttk.Button(row, text=t, state='disabled', command=c) for t, c in
                             [('出力フォルダを開く', lambda: self.open('dir')), ('縦を再生', lambda: self.open('tate')),
                              ('横を再生', lambda: self.open('yoko'))]]
        for b in self.open_buttons:
            b.pack(side='left', padx=(0, 6))
        self.out_dir = None
        self.q = queue.Queue()
        self.pump()

    def pick_video(self):
        p = filedialog.askopenfilename(title='歌の動画を選ぶ', filetypes=[('動画', '*.mp4 *.mov *.m4v *.MOV *.MP4'), ('すべて', '*.*')])
        if p:
            self.video.set(p)

    def pick_image(self):
        p = filedialog.askopenfilename(title='背景の画像を選ぶ', filetypes=[('画像', '*.jpg *.jpeg *.png *.webp *.heic'), ('すべて', '*.*')])
        if p:
            self.bg_image.set(p)

    # Tkinter の画面は作ったスレッドからしか触れない。裏の処理は q に頼みごとを入れ、画面側が 0.1秒ごとに拾って実行する
    def pump(self):
        while not self.q.empty():
            self.q.get_nowait()()
        self.root.after(100, self.pump)

    def ui(self, fn):
        self.q.put(fn)

    def say(self, msg, progress=None):
        def apply():
            self.status.set(msg)
            if progress is not None:
                self.bar['value'] = progress
        self.ui(apply)

    def write_log(self, text):
        def apply():
            self.log.configure(state='normal')
            self.log.insert('end', text + '\n')
            self.log.see('end')
            self.log.configure(state='disabled')
        self.ui(apply)

    def open(self, what):
        if not self.out_dir:
            return
        os.startfile(self.out_dir if what == 'dir' else self.out_dir / f'{what}.mp4')

    def start(self):
        src = self.video.get().strip()
        if not src or not pathlib.Path(src).is_file():
            messagebox.showwarning('シルエット仕上げ', '動画を選んでください。')
            return
        img_path = self.bg_image.get().strip()
        if img_path and not pathlib.Path(img_path).is_file():
            messagebox.showwarning('シルエット仕上げ', '背景の画像が見つかりません。')
            return
        lines = [l.strip() for l in self.lyrics.get('1.0', 'end').splitlines() if l.strip()]
        self.out_dir = OUT_ROOT / f'{pathlib.Path(src).stem}_{time.strftime("%Y%m%d-%H%M%S")}'
        self.go.configure(state='disabled')
        for b in self.open_buttons:
            b.configure(state='disabled')
        threading.Thread(target=self.work, args=(src, img_path, lines, self.preset.get()), daemon=True).start()

    def work(self, src, img_path, lines, preset):
        t0 = time.time()
        try:
            self.say('AIを読み込んでいます…（初回のみ数十秒）', 0)
            import cv2
            import numpy as np
            import pipeline
            pipeline.load()
            img = None
            if img_path:
                raw = cv2.imdecode(np.fromfile(img_path, np.uint8), cv2.IMREAD_COLOR)  # 日本語パス対応
                if raw is None:
                    raise ValueError('背景の画像を読めませんでした')
                img = cv2.cvtColor(raw, cv2.COLOR_BGR2RGB)
            label = {'lyrics': '歌詞のタイミングを調べています', 'video': '人物を切り抜いて仕上げています', 'done': '書き出しています'}

            def progress(stage, p):
                left = ''
                if stage == 'video' and p > 0.02:
                    el = time.time() - t0
                    left = f'（残り約{int(el / p * (1 - p) / 60) + 1}分）'
                self.say(f'{label.get(stage, stage)}… {p:.0%}{left}', p)

            res = pipeline.run(src, self.out_dir, preset, img, lines, progress)
            for l in res['timed']:
                self.write_log(f"{l['start']:6.1f}秒〜{l['end']:6.1f}秒  {l['text']}")
            self.write_log(f"{res['frames']}コマ / {res['stats']['total_s']}秒（1コマ{res['stats']['sec_per_frame']}秒）")
            self.say(f'できました。{self.out_dir}', 1)
            self.ui(lambda: [b.configure(state='normal') for b in self.open_buttons])
        except Exception as e:
            msg = str(e)
            self.write_log(traceback.format_exc())
            self.say(f'止まりました: {msg}', 0)
            self.ui(lambda: messagebox.showerror('シルエット仕上げ', f'止まりました:\n{msg}'))
        finally:
            self.ui(lambda: self.go.configure(state='normal'))


if __name__ == '__main__':
    root = tk.Tk()
    App(root)
    root.mainloop()
