"""Company CodeBuddy adapter. SDK is optional for offline operation."""
import asyncio
from contextlib import aclosing
import json
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from ..app_settings import local_path, save_credentials, stored_password

def system_prompt():
    return Path(__file__).with_name("system.md").read_text(encoding="utf8")


ENDPOINT = "https://swhysc.copilot.qq.com"
LEVELS = ("low", "medium", "high", "xhigh", "max")


def key_file(settings):
    return local_path(settings.home/"research-key.local.json")


def connect(settings, password):
    path = key_file(settings)
    key = password.strip() or stored_password(path)
    models = request(key)
    if password.strip():
        save_credentials(path, {}, key)
    settings.update(research_models=models)
    return models


class Hidden:
    def __init__(self, library):
        self.library = library

    def __getattr__(self, name):
        return getattr(self.library, name)

    def open_process(self, command, *, creationflags=0, **kwargs):
        return self.library.open_process(command, creationflags=creationflags | subprocess.CREATE_NO_WINDOW, **kwargs)


def autonomous_prompt():
    return Path(__file__).with_name("autonomous.md").read_text(encoding="utf8")


class Failure(RuntimeError):
    def __init__(self, message, retry=False):
        super().__init__(message)
        self.retry = retry


def seconds(effort):
    return {"max":420,"xhigh":360,"high":300}.get(effort,180)


def failure(exc, stage="请求", limit=None):
    """Classify SDK errors locally. Never copy their payload, request or stderr to logs."""
    if isinstance(exc,Failure):
        return exc
    errors = [exc]
    for e in errors:
        if len(errors)>=8:
            break
        errors.extend(getattr(e,"exceptions",())[:5])
        if getattr(e,"__cause__",None):
            errors.append(e.__cause__)
    raw = " ".join(str(x)[:4096] for x in errors).lower()
    codes = [getattr(x,"status_code",None) or getattr(getattr(x,"response",None),"status_code",None)
             for x in errors]
    match = re.search(r"(?:http(?:/\d\.\d)?|status(?:_code)?|code|error|^)\D{0,10}([45]\d\d)\b",raw)
    code = next((int(c) for c in codes if str(c).isdigit() and 400<=int(c)<600),
                int(match[1]) if match else None)
    prefix = stage+(" HTTP "+str(code) if code else "")+" · "
    if code==401 or any(v in raw for v in ("unauthorized","invalid api key","authentication","invalid_api_key")):
        return Failure(prefix+"认证失败，请在设置重新验证企业密钥")
    if code==403 or "permission_denied" in raw or "forbidden" in raw:
        return Failure(prefix+"无访问权限，请核对企业模型授权")
    if code==429 or "rate_limit" in raw or "too many requests" in raw:
        return Failure(prefix+"请求限流，请检查频率与额度",True)
    if code==413 or any(v in raw for v in ("context length","context_length","prompt is too long","prompt too long","上下文过长","context window","too many tokens")):
        return Failure(prefix+"上下文超限，需缩短输入",True)
    if code==404 or "model_not_found" in raw:
        return Failure(prefix+"端点或模型不可用，请刷新模型列表")
    if code in (408,504) or any(isinstance(x,TimeoutError) for x in errors) or "timeout" in raw or "timed out" in raw:
        return Failure(prefix+"超时"+(f"（请求上限 {limit} 秒）" if limit else ""),True)
    if code and 500<=code:
        return Failure(prefix+"企业服务或网关异常",True)
    if code in (400,422) or "unsupported" in raw:
        return Failure(prefix+"请求参数不支持，请核对模型和推理等级")
    if "certificate" in raw or "ssl" in raw:
        return Failure(prefix+"TLS 证书校验失败，请检查公司网络")
    if "getaddrinfo" in raw or "enotfound" in raw:
        return Failure(prefix+"DNS 解析失败",True)
    if isinstance(exc,(FileNotFoundError,PermissionError,ImportError)):
        return Failure(prefix+"SDK 或客户端缺失、启动权限不足，请检查安装")
    if "connect" in raw or "econn" in raw or isinstance(exc,ConnectionError):
        return Failure(prefix+"网络连接失败，请检查公司网络和代理",True)
    if isinstance(exc,(AttributeError,TypeError)):
        return Failure(prefix+"SDK 参数或响应结构不兼容，请核对安装版本")
    name = type(errors[-1]).__name__
    return Failure(prefix+"模型异常 · "+(name if re.fullmatch("[A-Za-z_]{1,48}",name) else "未知异常")+"，未识别服务错误码",True)


def request(key, model="", effort="default", prompt="", *, system=None, timeout=None):
    limit = max(1,int(timeout or seconds(effort))) if model else 30
    stage = "启动 SDK"
    try:
        import codebuddy_agent_sdk as sdk
        if sys.platform == "win32":
            from codebuddy_agent_sdk.transport import subprocess as transport
            if not isinstance(transport.anyio, Hidden):
                transport.anyio = Hidden(transport.anyio)
    except ImportError:
        raise Failure("当前 Python 缺少 CodeBuddy SDK，请使用模块内的安装脚本后重启。") from None

    async def run(folder):
        nonlocal stage
        endpoint = {"endpoint": ENDPOINT}
        options = {}
        if model:
            options.update(model=model, max_turns=1, system_prompt=system or system_prompt())
            if effort in LEVELS:
                endpoint["alwaysThinkingEnabled"] = True
                options["effort"] = effort
        binary = Path(sdk.__file__).parent/"bin"/"codebuddy-headless.exe"
        if binary.is_file():
            options["codebuddy_code_path"] = binary
        opt = sdk.CodeBuddyAgentOptions(
            cwd=folder, request_timeout_ms=limit*1000, tools=[], persist_session=False, setting_sources=[],
            # The pinned transport rebuilds options and drops request_timeout_ms on its CLI copy.
            extra_args={"settings": json.dumps(endpoint), "strict-mcp-config": None,
                        "request-timeout-ms": str(limit*1000)},
            env={"CODEBUDDY_API_KEY": key, "CODEBUDDY_CONFIG_DIR": folder, "CODEBUDDY_AUTH_TOKEN": "",
                 "CODEBUDDY_INTERNET_ENVIRONMENT": "cloudhosted", "CODEBUDDY_BASE_URL": "",
                 "CODEBUDDY_CUSTOM_HEADERS": "", "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "",
                 "DISABLE_AUTOUPDATER": "1"}, **options)
        if not model:
            stage = "查询模型列表"
            async with sdk.CodeBuddySDKClient(options=opt) as client:
                models = await client.get_available_models_raw()
            result = {}
            for item in models:
                name = item.get("modelId") or item.get("id")
                reasoning = item.get("reasoning") or {}
                levels = (reasoning.get("supportedEfforts") or []) if isinstance(reasoning, dict) else []
                if name:
                    result[name] = ["default"]+[v for v in LEVELS if v in levels]
            if not result:
                raise Failure("企业模型列表为空，请确认权限")
            return result
        text = ""
        stage = "等待模型响应"
        async with aclosing(sdk.query(prompt=prompt, options=opt)) as messages:
            async for msg in messages:
                if type(msg).__name__=="ErrorMessage":
                    raise failure(RuntimeError(msg.error),stage,limit)
                if isinstance(msg, sdk.AssistantMessage):
                    stage = "接收模型输出"
                    chunk = "".join(b.text for b in msg.content if isinstance(b, sdk.TextBlock))
                    if msg.error:
                        raise failure(RuntimeError(str(msg.error)+" "+chunk),stage,limit)
                    if chunk:
                        text = chunk
                elif isinstance(msg, sdk.ResultMessage):
                    if msg.is_error:
                        raise failure(RuntimeError(str(getattr(msg,"errors",""))+" "+str(msg.result)),stage,limit)
                    if not (text or msg.result):
                        raise Failure("模型返回空正文，请检查输出限制",True)
                    usage = msg.usage
                    return text or msg.result, (usage.input_tokens+usage.output_tokens if usage else None)
        raise Failure("模型连接提前结束，未收到结果回执",True)

    async def bounded(folder):
        return await asyncio.wait_for(run(folder), timeout=limit)

    try:
        with TemporaryDirectory(prefix="minute-research-") as folder:
            return asyncio.run(bounded(folder))
    except Failure:
        raise
    except Exception as exc:
        raise failure(exc,stage,limit) from None
