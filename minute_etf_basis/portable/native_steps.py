"""Turn native phase markers + process exit into fixed, exportable results."""
from . import ufx_offline as checks

STEPS = {"box": "零网络权限隔离", "dll": "加载 t2sdk.dll", "pyd": "导入 py_t2sdk",
         "init": "SDK 初始化", "final": "SDK 释放与退出"}
checks.MESSAGES.update({
    "isolated": ("通过", "已核验 AppContainer 令牌且未授予网络能力。"),
    "loaded": ("通过", "已在独立进程加载二进制文件。"),
    "returned": ("已返回", "函数正常返回，未验证业务许可或服务器连接。"),
    "skipped": ("未执行", "前置步骤未完成，请先查看上一项异常。"),
    "native_hash": ("已阻止", "固定目录文件不匹配或缺失，请将完整包解压至新目录。"),
    "box_profile": ("已阻止", "无法创建临时 AppContainer。请反馈报告，不要更改安全策略。"),
    "box_folder": ("已阻止", "隔离目录不可用，未加载厂商文件。"),
    "box_copy": ("已阻止", "无法准备隔离文件，请核对磁盘空间与程序运行权限。"),
    "box_job": ("已阻止", "无法建立进程退出保护。"),
    "box_attrs": ("已阻止", "无法启用隔离启动参数。"),
    "box_denied": ("已阻止", "系统拒绝隔离进程启动，请反馈拦截提示类型。"),
    "box_spawn": ("已阻止", "无法启动隔离解释器。"),
    "box_token": ("已阻止", "未通过零网络权限验证，禁止继续。"),
    "box_cleanup": ("提示", "临时隔离目录清理未确认，请反馈报告。"),
    "native_timeout": ("超时", "隔离进程未按时返回，已请求终止。"),
    "native_exit": ("失败", "隔离进程异常退出或阶段信息不完整。"),
    "native_crash": ("失败", "原生进程访问冲突，停止重试并反馈报告。"),
    "native_dep": ("失败", "找不到依赖模块，请反馈系统 VC 检查及此步骤。"),
    "native_arch": ("失败", "系统拒绝二进制格式或位数。"),
    "native_dll": ("失败", "DLL 加载或其内部初始化失败。"),
    "native_import": ("失败", "扩展导入或初始化函数查找失败，请核实 SDK 配套版本。"),
    "native_init": ("失败", "PyT2sdkInitialize 抛出异常，已结束独立进程。"),
    "native_final": ("失败", "PyT2sdkFinalize 抛出异常，已结束独立进程。"),
    "native_review": ("待核实", "初始化或释放返回了未约定的值，请核对厂商定义。"),
})
ERRORS = {30: "box_token", 40: "native_dll", 41: "native_dep", 42: "native_arch",
          43: "native_dll", 44: "native_import", 45: "native_init", 46: "native_final",
          47: "native_review", 0xC0000005: "native_crash", 0xC0000135: "native_dep"}


def classify(status, ticks, elapsed):
    count = len(ticks)
    durations = [max(0, b-a) for a, b in zip(ticks, ticks[1:])]
    durations.insert(0, max(0, elapsed - sum(durations)))
    rows = [["skipped", 0] for _ in STEPS]
    for i, code in enumerate(("isolated", "loaded", "loaded", "returned", "returned")[:count]):
        rows[i] = [code, durations[i]]
    if status != 0 or count != len(rows):
        code = status if isinstance(status, str) else ERRORS.get(status, "native_exit")
        index = min(count, len(rows)-1)
        rows[index] = [code, elapsed if not count else rows[index][1]]
        if status == 47:
            rows[3][0] = code
    return rows
