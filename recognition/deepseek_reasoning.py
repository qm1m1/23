# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/deepseek_reasoning.py
@date: 2026-08-25
@desc: Claude 语义推理模块（从 semantic/deepseek_reasoning.py 迁移）
      把「物体检测结果 + OCR 文字结果」组织成提示词，交给 Claude 进行语义推理。
      API Key 统一由 common/api_config.py 管理，支持配置 URL/模型名。
"""

from openai import OpenAI

from common.api_config import (
    get_deepseek_api_key,
    get_deepseek_base_url,
    get_deepseek_max_input_tokens,
    get_deepseek_max_tokens,
    get_deepseek_model,
    get_deepseek_temperature,
    get_deepseek_timeout_seconds,
    get_deepseek_top_p,
    get_deepseek_max_retries,
    get_deepseek_organization,
)

SYSTEM_PROMPT = (
    "你是一个监控摄像头画面理解助手。"
    "根据给定的物体检测结果和文字识别结果，"
    "用简洁的中文描述当前监控画面中发生了什么。"
    "物体识别的能力有限、不一定准确，请根据物体类型和识别到的文字综合推测画面里到底是什么，直接给出结论，不要解释识别过程。"
    "识别到的文字可能是零散、混乱的，请结合经验判断这些文字代表的含义。"
    "描述时说明物体在画面中的大致位置（如画面左侧、右上角、中央等）。"
)


def build_prompt(objects, text, telemetry=None):
    """构造给 LLM 的提示词。"""
    object_names = "、".join(obj.get("type", "") for obj in objects) or "（无）"
    text_clean = text.strip() or "（无）"
    prompt = (
        f"物体检测结果：{object_names}\n"
        f"文字识别结果：{text_clean}\n"
    )
    if telemetry:
        from recognition.telemetry import format_telemetry
        prompt += f"无人机实时位置与飞行状态：{format_telemetry(telemetry)}\n"
    return prompt + "请结合画面与飞行位置描述当前发生了什么。"


def _clip_text(text, max_tokens):
    """
    按 token 上限粗略截断文本，超出部分用省略号收尾。

    估算规则：中文等全角字符约 1 token，其余字符约 4 个折合 1 token。
    这是近似值，目的是在喂给模型前控制输入成本，避免提示词无限膨胀。
    """
    if not text or max_tokens <= 0:
        return text

    budget = float(max_tokens)
    used = 0.0
    out = []
    for ch in text:
        cost = 1.0 if ("\u4e00" <= ch <= "\u9fff") else 0.25
        if used + cost > budget:
            out.append("…")
            break
        out.append(ch)
        used += cost
    return "".join(out)


def reason(objects, text, model=None, max_tokens=None, max_input_tokens=None, telemetry=None):
    """
    调用 Claude 进行语义推理。

    :param objects: 物体检测结果列表
    :param text: OCR 文字内容（或调用方已拼好的提示词）
    :param model: 模型 ID，默认读取配置
    :param max_tokens: 单次输出 token 上限，默认读取配置
    :param max_input_tokens: 单次输入 token 上限，默认读取配置，0 表示不限制
    :return: 模型输出的一句话结论
    """
    model = model or get_deepseek_model()
    if max_tokens is None:
        max_tokens = get_deepseek_max_tokens()
    if max_input_tokens is None:
        max_input_tokens = get_deepseek_max_input_tokens()

    # 输入侧：先拼提示词，再按 token 上限截断，控制每次调用成本
    prompt = build_prompt(objects, text, telemetry=telemetry)
    prompt = _clip_text(prompt, max_input_tokens)

    api_key = get_deepseek_api_key()
    if not api_key:
        raise RuntimeError("语义理解服务尚未配置 API Key")

    client_kwargs = {
        "api_key": api_key,
        "base_url": get_deepseek_base_url(),
        "timeout": get_deepseek_timeout_seconds(),
        "max_retries": get_deepseek_max_retries(),
    }
    organization = get_deepseek_organization()
    if organization:
        client_kwargs["organization"] = organization
    client = OpenAI(
        **client_kwargs,
    )

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        stream=False,
        temperature=get_deepseek_temperature(),
        top_p=get_deepseek_top_p(),
        max_tokens=max_tokens,
    )

    return response.choices[0].message.content
