"""Checks for reading titles and lyric files: python tests/lyrics_test.py (no network)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from karaoke.align import place  # noqa: E402
from karaoke.lyrics import Candidate, drop_partial, in_script_of, judge, parse_lrc, parse_yrc, queries, subtitled, tidy  # noqa: E402

# ── titles ──
asked = queries("在百万豪装录音棚大声听  黄诗扶《九万字》【Hi-res】")
assert (asked[0].text, asked[0].track) == ("九万字 黄诗扶", "九万字"), asked
assert queries("周杰倫-一路向北")[0].text == "周杰伦 一路向北"
assert queries("孫燕姿 Sun Yan-Zi - 壞天氣 Bad Weather (official 官方完整版MV)")[0].text == "孙燕姿 Sun Yan-Zi 坏天气 Bad Weather"
assert [q.track for q in queries("Billie Eilish - Birds of A Feather (Karaoke Version)")[1:]] == ["Birds of A Feather", "Billie Eilish"]
assert subtitled("周杰倫 -  青花瓷 [KTV].mpg") and subtitled("Laufey - Valentine (Lyrics)") and not subtitled("周杰倫-一路向北")


def verdict(name, artist, length, title, uploader="", duration=240.0):
    return judge(Candidate("netease", "1", name, artist, length), title, uploader, duration)


# The right song by the right singer, even at a slightly different length.
right = verdict("一路向北", "周杰伦", 295, "周杰倫-一路向北", duration=294)
assert right.named and right.credited and right.fits and right.strong
# Somebody else's song of the same name does not fit, unless it runs to the same second.
assert not verdict("月光", "王心凌", 200, "【4K60FPS】胡彦斌《月光》经典中国风神曲").fits
assert verdict("拋物線 (Live)", "Tanya Chua", 241, "蔡健雅  拋物線 KTV 高清修復版").fits
# A song the title never mentions never fits, however alike the length.
assert not verdict("布拉格广场", "蔡依林", 294, "周杰倫-一路向北", duration=294).fits
# Another cut of the right song is kept back for checking against the voice.
cut = verdict("入梦", "龚淑均 / 小时姑娘", 244, "【原创古风】入梦（演唱：龚淑均&小时姑娘）", duration=208)
assert cut.order and not cut.fits
# Part of a longer name in the same title is another song, unless its singer is named too.
whole = verdict("天上掉下个林妹妹", "黄诗扶", 252, "【翻跳】天上掉下个林妹妹", duration=240)
part = verdict("林妹妹", "胡彦斌", 241, "【翻跳】天上掉下个林妹妹", duration=240)
assert part.fits
drop_partial([whole, part])
assert whole.named and not part.fits

# The right singer comes first, the closer length first among those; a cover of the same length comes after.
near, far = verdict("如愿", "王菲", 266, "王菲《如愿》", duration=266), verdict("如愿", "王菲", 252, "王菲《如愿》", duration=266)
cover = verdict("如愿", "某某", 266, "王菲《如愿》", duration=266)
assert near.order < far.order < cover.order < cut.order

# ── line-timed lyrics ──
LRC = """[ar:someone]
[00:00.00] 作词 : 甲
[00:00.90] 作曲 : 乙
[00:12.50]第一句
[00:16.00]第二句
[00:20.00]
[00:40.250][01:10.25]副歌一句
[00:45.00]最后一句 : 其实还是歌词
[00:50.00]<00:50.00>with <00:50.50>inline <00:51.00>stamps
[01:20.00] 混音 : 丙
[01:21.00]——  End ——
"""
lines = tidy(parse_lrc(LRC))
assert [line[2] for line in lines] == ["第一句", "第二句", "副歌一句", "最后一句 : 其实还是歌词", "with inline stamps", "副歌一句"], lines
assert lines[0][:2] == [12.5, 16.0]  # a line ends when the next begins
assert lines[1][:2] == [16.0, 20.0]  # or at the empty line that marks silence
assert lines[2][0] == 40.25 and 44 <= lines[2][1] <= 45  # or after about as long as it takes to sing
assert lines[-1][0] == 70.25

# Headings made of the song's and singers' names go; the same words as a sung line stay.
headed = tidy(parse_lrc("[00:00.00]杨宗纬\n[00:01.00]凉凉(& 张碧晨)\n[00:09.50]入夜渐微凉\n[00:14.00]繁花落地成霜\n[00:20.00]凉凉"), "凉凉(Live)", "张碧晨, 杨宗纬")
assert [line[2] for line in headed] == ["入夜渐微凉", "繁花落地成霜"], headed

# ── word-timed lyrics ──
YRC = """{"t":0,"c":[{"tx":"作词: "},{"tx":"某某"}]}
[0,0](0,0,0) 作词 : 汀洲
[12000,3000](12000,500,0)红(12500,500,0)尘(13000,2000,0)滚滚
[16000,2500](16000,400,0)Hello (16400,300,0)(oh) (16700,1800,0)world
[30000,900](30000,900,0) 录音 : 某某
"""
worded = tidy(parse_yrc(YRC))
assert len(worded) == 2, worded
assert worded[0] == [12.0, 15.0, "红尘滚滚", [[12.0, 0.5, "红"], [12.5, 0.5, "尘"], [13.0, 2.0, "滚滚"]]]
assert worded[1][2] == "Hello (oh) world" and [w[2] for w in worded[1][3]] == ["Hello ", "(oh) ", "world"]

# ── script ──
assert in_script_of("周深《大鱼》", [[1.0, 2.0, "海浪無聲將夜幕深深淹沒"]])[0][2] == "海浪无声将夜幕深深淹没"
assert in_script_of("周杰倫-一路向北", [[1.0, 2.0, "後視鏡裏的世界"]])[0][2] == "後視鏡裏的世界"

# ── placing lyrics against the voice: (best shift, agreement there, agreement as they are) ──
assert place(3.76, 0.75, 0.43) == 3.76  # plainly better a few seconds on: the video has its own opening
assert place(0.15, 0.49, 0.45) == 0.0  # too small a shift to bother with
assert place(-0.55, 0.59, 0.45) == -0.55  # a small one is taken from where the voice comes in
assert place(5.4, 0.32, 0.31) == 0.0  # no better far off than where they are: left alone
assert place(-9.35, 0.23, 0.22) == 0.0 and place(-9.35, 0.23, 0.22, sure=False) is None  # faint, but nothing argues otherwise
assert place(43.65, 0.24, -0.07) is None and place(1.12, 0.18, 0.15) is None  # not this recording's lyrics

print("ok")
