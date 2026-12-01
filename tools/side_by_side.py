"""元動画と仕上がり動画を左右に並べた確認用の動画を作る（左＝元、右＝仕上がり）。
使い方: 「並べて確認.bat」をダブルクリック → 元動画 → 仕上がり動画（縦）の順に選ぶ。
        tools/.venv/Scripts/python tools/side_by_side.py 元.mp4 仕上がり.mp4 でも可。
結果:   仕上がり動画と同じフォルダに「<名前>_並べて確認.mp4」。できたら自動で開く。音は仕上がり側。
"""
import os
import pathlib
import subprocess
import sys

import imageio_ffmpeg

H = 1280  # 2本とも高さをこれに揃えて並べる（1920 のままだと横 2160 で重い）


def pick(title):
    from tkinter import Tk, filedialog
    root = Tk()
    root.withdraw()
    p = filedialog.askopenfilename(title=title, filetypes=[('動画', '*.mp4 *.mov *.m4v'), ('すべて', '*.*')])
    root.destroy()
    if not p:
        sys.exit(0)
    return p


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else pick('1. 元の動画を選んでください')
    out = sys.argv[2] if len(sys.argv) > 2 else pick('2. 仕上がった動画（縦）を選んでください')
    dst = pathlib.Path(out).with_name(pathlib.Path(out).stem + '_並べて確認.mp4')
    r = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-nostdin', '-hide_banner', '-y', '-i', src, '-i', out,
                        '-filter_complex', f'[0:v]scale=-2:{H},setsar=1[a];[1:v]scale=-2:{H},setsar=1[b];[a][b]hstack=shortest=1[v]',
                        '-map', '[v]', '-map', '1:a?', '-c:v', 'libx264', '-crf', '20', '-preset', 'fast', '-pix_fmt', 'yuv420p',
                        '-c:a', 'aac', '-shortest', '-map_metadata', '-1', str(dst)],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if r.returncode:
        msg = '\n'.join(r.stderr.strip().splitlines()[-8:])
        try:
            from tkinter import messagebox
            messagebox.showerror('並べて確認', f'作れませんでした:\n{msg}')
        except Exception:
            pass
        sys.exit(msg)
    print(dst)
    if len(sys.argv) <= 2:  # ダブルクリックで使ったときだけ、できた動画を開く
        os.startfile(dst)


if __name__ == '__main__':
    main()
