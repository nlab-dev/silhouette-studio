# 実行: python -m pytest worker/test_align.py  または  python worker/test_align.py
# アプリ側 align.test.mjs と同じ内容
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from align import align_lyrics


def test_kana_kanji_variation():
    lines = ['あれから僕たちは', 'ナニカを信じてこれたかな', '夜空の向こうには']
    segs = [
        {'start': 10, 'end': 13, 'text': 'あれからぼくたちは'},
        {'start': 14, 'end': 18, 'text': '何かを信じてこれたかな'},
        {'start': 30, 'end': 33, 'text': '夜空の向こうには'},
    ]
    r = align_lyrics(lines, segs, 60)
    assert 10 <= r[0]['start'] < 11
    assert 14 <= r[1]['start'] < 16
    assert 30 <= r[2]['start'] < 31
    assert r[1]['end'] < 25


def test_unmatched_line_interpolated():
    lines = ['あいうえお', 'かきくけこ', 'さしすせそ']
    segs = [
        {'start': 5, 'end': 7, 'text': 'あいうえお'},
        {'start': 8, 'end': 9, 'text': 'ご視聴ありがとうございました'},
        {'start': 20, 'end': 22, 'text': 'さしすせそ'},
    ]
    r = align_lyrics(lines, segs, 30)
    assert r[0]['start'] < r[1]['start'] < r[2]['start']
    assert r[2]['start'] >= 20


def test_empty():
    assert len(align_lyrics(['あ', 'い'], [], 10)) == 2
    assert align_lyrics([], [{'start': 0, 'end': 1, 'text': 'x'}], 10) == []


if __name__ == '__main__':
    for f in [test_kana_kanji_variation, test_unmatched_line_interpolated, test_empty]:
        f()
    print('ok')
