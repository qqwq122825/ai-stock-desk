"""模型输出不符合约定；仅传固定字段名与类型说明，不携带原始回复。"""


class ModelOutputError(ValueError):
    """HTTP 请求可能成功，但返回的内容不能用于决策或审核。"""
