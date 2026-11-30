"""props.new_boxes の確認（GPU・モデル不要）: python worker/test_props.py"""
import numpy as np

import props


def test_new_boxes():
    m = np.zeros((100, 100), bool)
    m[10:40, 10:30] = True                       # 引き継いだマイク（枠 10,10〜29,39）
    same, other = (11, 11, 30, 40), (60, 60, 90, 90)
    assert props.new_boxes([same, other], [m]).tolist() == [list(other)]   # 同じ物は足さない
    assert len(props.new_boxes([same, other], [])) == 2                    # 引き継ぎなしなら全部
    assert len(props.new_boxes([other], [m] * 6)) == 0                     # 上限6個を超えない
    assert props.new_boxes([], [m]).shape == (0, 4)


def test_linked():
    # ZENIさんの動画0秒の実際の枠: ポップガード(強)→マイク本体→スタンドとつながって全部残る
    zeni = [(82, 158, 181, 346), (19, 463, 103, 1017), (16, 223, 84, 538)]
    assert props.linked(zeni, [0.49, 0.32, 0.23], size=(1024, 576)) == zeni
    # ダンス動画の柵: 強い枠が無いので何も残さない
    assert props.linked([(26, 488, 572, 720), (39, 506, 69, 705)], [0.34, 0.28], size=(1024, 576)) == []
    # 強い枠から離れた弱い枠は捨てる
    assert props.linked([(0, 0, 10, 10), (400, 400, 420, 420)], [0.5, 0.3], size=(1024, 576)) == [(0, 0, 10, 10)]


if __name__ == '__main__':
    test_new_boxes()
    test_linked()
    print('OK')
