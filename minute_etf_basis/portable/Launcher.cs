using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

class Launcher {
    [STAThread]
    static int Main(string[] args) {
        bool check = args.Length == 1 && args[0] == "--self-test";
        int code = 90;
        try {
            string home = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtime");
            var info = new ProcessStartInfo(Path.Combine(home, "pythonw.exe"),
                "-I -B -S -m minute_etf_basis.portable_entry" + (check ? " --self-test" : ""));
            info.WorkingDirectory = home;
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            using (Process child = Process.Start(info)) {
                child.WaitForExit();
                code = child.ExitCode;
            }
        } catch (Exception) {
            code = 91;
        }
        if (!check && code != 0) {
            MessageBox.Show("启动未完成（" + code + "）。请完整解压到本机可写目录，保留 runtime 子目录。\n"
                + "可双击“离线自检.cmd”记录结果。若公司安全软件拦截，请停止并反馈提示类型，不要关闭防护。",
                "Delta1 UFX V0.2.0", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        return code;
    }
}
