"""Explain local feedback separately from the visual ranker's predictions."""

from collections import Counter

import numpy as np

from .ranking import preference_scores, vectors

# Merge common equivalents before counting; a picture can carry both spellings.
LABELS = {
    "landscape": "风景",
    "scenery": "风景",
    "outdoors": "户外",
    "indoors": "室内",
    "sky": "天空",
    "cloud": "云朵",
    "blue_sky": "蓝天",
    "sunset": "日落",
    "night": "夜景",
    "water": "水面",
    "ocean": "海景",
    "sea": "海景",
    "flower": "花朵",
    "tree": "树木",
    "snow": "雪景",
    "beach": "海滩",
    "portrait": "肖像",
    "solo": "单人构图",
    "upper_body": "半身构图",
    "full_body": "全身构图",
    "close-up": "特写",
    "from_side": "侧面视角",
    "looking_at_viewer": "直视镜头",
    "smile": "微笑",
    "blush": "脸红",
    "simple_background": "简洁背景",
    "monochrome": "单色画面",
    "dress": "连衣裙",
    "skirt": "半身裙",
    "school_uniform": "校服",
    "glasses": "眼镜",
    "hat": "帽子",
    "long_hair": "长发",
    "short_hair": "短发",
    "very_long_hair": "超长发",
    "ponytail": "马尾",
    "twintails": "双马尾",
    "bangs": "刘海",
    "hair_ornament": "发饰",
    "hair_ribbon": "发带",
    "braid": "辫子",
    "bow": "蝴蝶结",
    "ribbon": "丝带",
    "eyes_closed": "闭眼",
    "closed_eyes": "闭眼",
    "open_mouth": "张嘴",
    "closed_mouth": "闭嘴",
    "sitting": "坐姿",
    "standing": "站姿",
    "lying": "躺姿",
    "from_above": "俯视构图",
    "from_below": "仰视构图",
    "from_behind": "背影视角",
    "looking_back": "回眸",
    "multiple_girls": "多人女性角色",
    "2girls": "两位女性角色",
    "long_sleeves": "长袖",
    "short_sleeves": "短袖",
    "shirt": "衬衫",
    "jacket": "夹克",
    "swimsuit": "泳装",
    "bikini": "比基尼",
    "gloves": "手套",
    "thighhighs": "过膝袜",
    "bare_shoulders": "露肩",
    "barefoot": "赤脚",
    "wings": "翅膀",
    "animal_ears": "兽耳",
}
for color, name in {
    "red": "红",
    "pink": "粉",
    "orange": "橙",
    "yellow": "黄",
    "green": "绿",
    "blue": "蓝",
    "aqua": "水蓝",
    "purple": "紫",
    "black": "黑",
    "white": "白",
    "grey": "灰",
    "silver": "银",
    "brown": "棕",
    "blonde": "金",
    "multicolored": "彩",
}.items():
    LABELS[color + "_hair"] = name + "发"
    LABELS[color + "_eyes"] = name + "色眼睛"
    LABELS[color + "_background"] = name + "色背景"

IGNORE = {
    "highres",
    "absurdres",
    "tagme",
    "original",
    "signature",
    "watermark",
    "commentary_request",
    "1girl",
    "1boy",
}


def labels(row):
    tags = (row["tags"] or "").casefold().split()
    return {
        LABELS.get(tag, tag.replace("_", " "))
        for tag in tags
        if tag not in IGNORE and len(tag) <= 40 and ":" not in tag
    }


def frequencies(rows):
    return Counter(tag for tags in rows for tag in tags)


def distinctive(group, other):
    """Require repeated evidence, not just a tag common across both groups."""
    if len(group) < 2:
        return ""
    counts, rest = frequencies(group), frequencies(other)
    ranked = []
    for tag, n in counts.items():
        gap = n / len(group) - rest[tag] / max(1, len(other))
        if n >= 2 and gap >= 0.1:
            ranked.append((-gap, -n, tag))
    return "、".join(f"「{tag}」" for _, _, tag in sorted(ranked)[:3])


def summarize(positive, negative, feedback, candidates):
    liked = positive + [r for r in feedback if r["stars"] >= 4]
    disliked = negative + [r for r in feedback if r["stars"] <= 2]
    good = list(filter(None, map(labels, liked)))
    bad = list(filter(None, map(labels, disliked)))
    lines = []
    evidence = f"正向样本 {len(liked)} 张 · 负向样本 {len(disliked)} 张 · 其中带有效标签 {len(good) + len(bad)} 张"
    if tags := distinctive(good, bad):
        lines.append(f"你喜欢的作品里，比较常见的元素是{tags}。")
    if tags := distinctive(bad, good):
        lines.append(f"低分纯养料和「不喜欢」的作品里，比较常见的元素是{tags}。")

    # Score a bounded sample without publishing new recommendations, applying
    # exploration, or using candidate tags as model inputs. Don't split ties.
    if liked and len(liked) + len(disliked) >= 3 and len(candidates) >= 16:
        scores = preference_scores(vectors(candidates), positive, negative, feedback)
        cutoff = np.quantile(scores, 0.75)
        top, rest = [], []
        for row, score in zip(candidates, scores):
            if tags := labels(row):
                (top if score > cutoff else rest).append(tags)
        if min(len(top), len(rest)) >= 3 and (tags := distinctive(top, rest)):
            lines.append(
                f"视觉模型预测，你可能会喜欢带有{tags}的作品。这些元素在匹配分较高的候选中更常见。"
            )
            evidence += f" · 预测对比 {len(top) + len(rest)} 张候选"
    if not lines:
        if not liked and not disliked:
            lines.append("目前还看不出你偏爱哪类画面，尚未收到明确的喜欢或不喜欢信号。")
        elif not good and not bad:
            lines.append("已有视觉样本，但缺少可描述画面的标签，暂时无法概括具体题材。")
        else:
            lines.append("目前还没有反复出现、能区分你喜好的画面特征。")
    return lines, evidence
