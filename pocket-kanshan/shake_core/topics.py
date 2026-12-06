"""Finite public themes, never arbitrary user text or personally identifying data."""

import re

THEMES = {
    "study": "学习方法",
    "career": "求职经验",
    "stress": "压力调节",
    "sleep": "睡眠习惯",
    "relationships": "人际相处",
    "hobby": "兴趣爱好",
    "exercise": "运动习惯",
    "programming": "编程学习",
    "ai": "人工智能",
    "digital": "数码产品",
    "travel": "旅游攻略",
    "photography": "摄影技巧",
    "food": "美食烹饪",
    "pets": "宠物养护",
}

KEYWORDS = {
    "study": ("学习", "复习", "考试", "考研", "读书", "课程"),
    "career": ("求职", "工作", "职业", "面试", "简历", "就业"),
    "stress": ("压力", "焦虑", "紧张", "烦恼", "心情"),
    "sleep": ("睡眠", "失眠", "睡觉", "熬夜"),
    "relationships": ("人际", "朋友", "相处", "沟通", "关系"),
    "hobby": ("兴趣", "爱好", "绘画", "音乐", "摄影"),
    "exercise": ("运动", "健身", "跑步", "锻炼"),
    "programming": ("编程", "代码", "python", "java", "javascript", "c++", "程序开发"),
    "ai": ("人工智能", "ai", "大模型", "机器学习", "深度学习", "chatgpt"),
    "digital": ("数码", "手机", "电脑", "笔记本", "显卡", "平板", "耳机"),
    "travel": ("旅游", "旅行", "出游", "自驾游", "游玩攻略"),
    "photography": ("摄影", "拍照", "拍摄", "相机"),
    "food": ("美食", "烹饪", "做菜", "菜谱", "食谱", "早餐", "午餐", "晚餐", "下厨"),
    "pets": ("宠物", "养猫", "养狗", "猫咪", "狗狗"),
}


def question_context(question_text: str) -> dict:
    """Map locally to public themes; the original question never enters provider context."""
    lowered = question_text.lower()

    def contains(word):
        # Latin keywords need boundaries: e.g. "mail" is not an AI query.
        if word.isascii():
            return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", lowered)
        return word in question_text

    tags = [tag for tag, words in KEYWORDS.items() if any(contains(word) for word in words)]
    if "photography" in tags and "hobby" in tags:
        tags.remove("hobby")
    if ("programming" in tags or "ai" in tags) and "study" in tags:
        tags.remove("study")
    return {
        "tags": tags,
        "intent": "knowledge",
        "mode": "contextual" if question_text else "random",
    }
