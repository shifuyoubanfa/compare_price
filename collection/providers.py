"""Credential selection and official endpoints for model-backed collection jobs."""
import json
import os
import re
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.request import HTTPRedirectHandler, build_opener


ZHIPU_MODEL = "glm-4.6v-flash"
SHARED_DASHSCOPE_HOSTS = {
    "cn-beijing": "dashscope.aliyuncs.com",
    "ap-southeast-1": "dashscope-intl.aliyuncs.com",
    "us-east-1": "dashscope-us.aliyuncs.com",
    "cn-hongkong": "cn-hongkong.dashscope.aliyuncs.com",
}
WORKSPACE_REGIONS = set(SHARED_DASHSCOPE_HOSTS) | {"ap-northeast-1", "eu-central-1"}


class ProviderError(ValueError):
    def __init__(self, code, message, *, http_status=None, provider_code=None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.provider_code = provider_code


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    api_key: str = field(repr=False)
    base_url: str
    native_base_url: str
    vision_model: str
    text_model: str


def _bailian_host():
    region = os.environ.get("DASHSCOPE_REGION", "").strip() or "cn-beijing"
    if region not in WORKSPACE_REGIONS:
        raise ProviderError("configuration", "DASHSCOPE_REGION 需要填写百炼支持的地域代码")
    workspace = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip()
    if workspace:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", workspace):
            raise ProviderError("configuration", "DASHSCOPE_WORKSPACE_ID 需要填写业务空间 ID")
        return f"{workspace}.{region}.maas.aliyuncs.com"
    if region not in SHARED_DASHSCOPE_HOSTS:
        raise ProviderError("configuration", "该地域需要填写 DASHSCOPE_WORKSPACE_ID")
    return SHARED_DASHSCOPE_HOSTS[region]


def load_provider(name=None, *, api_key=None, require_key=True):
    if name is None and api_key is not None:
        name = "zhipu"  # The original Python API accepted a positional Zhipu key.
    name = name or os.environ.get("PRICE_AI_PROVIDER", "").strip().lower()
    if not name:
        if os.environ.get("ZHIPU_API_KEY", "").strip():
            name = "zhipu"
        elif os.environ.get("DASHSCOPE_API_KEY", "").strip():
            name = "bailian"
        elif require_key:
            raise ProviderError("missing_key", "请配置 DASHSCOPE_API_KEY（百炼）或 ZHIPU_API_KEY（智谱）")
        else:
            name = "zhipu"
    if name not in {"bailian", "zhipu"}:
        raise ProviderError("configuration", "PRICE_AI_PROVIDER 应为 bailian 或 zhipu")
    variable = "DASHSCOPE_API_KEY" if name == "bailian" else "ZHIPU_API_KEY"
    key = (os.environ.get(variable, "") if api_key is None else api_key).strip()
    if not key and require_key:
        raise ProviderError("missing_key", f"未配置 {variable}")
    if key and (not key.isascii() or not key.isprintable() or " " in key):
        raise ProviderError("configuration", f"{variable} 格式无效")
    if name == "zhipu":
        base = "https://open.bigmodel.cn/api/paas/v4"
        return Provider(name, "智谱", key, base, base, ZHIPU_MODEL, ZHIPU_MODEL)
    origin = f"https://{_bailian_host()}"
    return Provider(
        name, "阿里云百炼", key, f"{origin}/compatible-mode/v1", f"{origin}/api/v1",
        os.environ.get("DASHSCOPE_VISION_MODEL", "").strip() or "qwen3.8-flash",
        os.environ.get("DASHSCOPE_TEXT_MODEL", "").strip() or "qwen3.8-flash",
    )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urlopen(request, *, timeout):
    """Open a credentialed request without following HTTP redirects."""
    return build_opener(_NoRedirect()).open(request, timeout=timeout)


_BAILIAN_ERRORS = {
    "insufficient_quota": "quota_exhausted", "AllocationQuota.FreeTierOnly": "quota_exhausted",
    "Throttling.AllocationQuota": "quota_exhausted", "Arrearage": "quota_exhausted",
    "invalid_api_key": "authentication", "InvalidApiKey": "authentication",
    "access_denied": "permission_denied", "AccessDenied": "permission_denied",
    "AccessDenied.Unpurchased": "permission_denied", "Model.AccessDenied": "permission_denied",
    "Workspace.AccessDenied": "permission_denied",
    "model_not_found": "model_unavailable", "ModelNotFound": "model_unavailable",
    "rate_limit_exceeded": "rate_limited", "Throttling.RateQuota": "rate_limited",
}
_ERROR_MESSAGES = {
    "quota_exhausted": "可用额度不足，请检查该模型的配额及账单状态",
    "authentication": "鉴权失败，请检查密钥和地域",
    "permission_denied": "拒绝访问，请检查业务空间和模型权限",
    "model_unavailable": "模型或调用地址不可用",
    "rate_limited": "请求被限流",
    "api_error": "请求失败",
}


def classify_http_error(provider, exc):
    """Extract only known vendor error codes; upstream messages may include secrets."""
    status = exc.code
    vendor_code = None
    category = {401: "authentication", 429: "rate_limited"}.get(status, "api_error")
    if provider.name == "bailian":
        if status in {403, 404}:
            category = "permission_denied" if status == 403 else "model_unavailable"
        try:
            raw = exc.read(8193)
            if len(raw) <= 8192:
                body = json.loads(raw)
                code = body.get("error", body).get("code")
                if isinstance(code, str) and code in _BAILIAN_ERRORS:
                    vendor_code = code
                    category = _BAILIAN_ERRORS[code]
        except (OSError, HTTPException, ValueError, AttributeError, RecursionError):
            pass
    elif status == 403:
        category = "authentication"
    detail = f"HTTP {status}" if vendor_code is None else f"HTTP {status} · {vendor_code}"
    return ProviderError(category, f"{provider.label}{_ERROR_MESSAGES[category]}（{detail}）",
                         http_status=status, provider_code=vendor_code)
