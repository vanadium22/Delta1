"""Company CodeBuddy adapter. SDK is optional for offline operation."""
import asyncio
from contextlib import aclosing
import json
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


def request(key, model="", effort="default", prompt="", *, system=None):
    try:
        import codebuddy_agent_sdk as sdk
        if sys.platform == "win32":
            from codebuddy_agent_sdk.transport import subprocess as transport
            if not isinstance(transport.anyio, Hidden):
                transport.anyio = Hidden(transport.anyio)
    except ImportError:
        raise RuntimeError("当前 Python 缺少 CodeBuddy SDK，请使用模块内的安装脚本后重启。") from None

    async def run(folder):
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
            cwd=folder, tools=[], persist_session=False, setting_sources=[],
            extra_args={"settings": json.dumps(endpoint), "strict-mcp-config": None},
            env={"CODEBUDDY_API_KEY": key, "CODEBUDDY_CONFIG_DIR": folder, "CODEBUDDY_AUTH_TOKEN": "",
                 "CODEBUDDY_INTERNET_ENVIRONMENT": "cloudhosted", "CODEBUDDY_BASE_URL": "",
                 "CODEBUDDY_CUSTOM_HEADERS": "", "OPENAI_API_KEY": "", "DEEPSEEK_API_KEY": "",
                 "DISABLE_AUTOUPDATER": "1"}, **options)
        if not model:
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
                raise RuntimeError()
            return result
        text = ""
        async with aclosing(sdk.query(prompt=prompt, options=opt)) as messages:
            async for msg in messages:
                if isinstance(msg, sdk.AssistantMessage):
                    if msg.error:
                        raise RuntimeError()
                    text = "".join(b.text for b in msg.content if isinstance(b, sdk.TextBlock))
                elif isinstance(msg, sdk.ResultMessage):
                    if msg.is_error or not (text or msg.result):
                        raise RuntimeError()
                    usage = msg.usage
                    return text or msg.result, (usage.input_tokens+usage.output_tokens if usage else None)
        raise RuntimeError()

    async def bounded(folder):
        return await asyncio.wait_for(run(folder), timeout=150 if model else 30)

    try:
        with TemporaryDirectory(prefix="minute-research-") as folder:
            return asyncio.run(bounded(folder))
    except (TimeoutError, asyncio.TimeoutError):
        raise TimeoutError("企业模型请求超时") from None
    except Exception:
        raise RuntimeError("企业模型请求失败，请检查 SDK、公司网络、密钥和模型权限。") from None
