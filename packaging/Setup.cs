// Newses 安裝程式（.NET Framework 4，Windows 10、11 內建）。
// 內含 payload.zip 時是安裝；沒有時是解除安裝（Uninstall.exe 就是同一份程式）。
// 只裝到目前使用者的資料夾，不需要系統管理員。
//   /S 不顯示視窗   /DIR=資料夾   /RUN 裝完開啟   /PID=等這個程序結束   /NODESKTOP 不放桌面捷徑
//   /NOSHELL 不寫登錄檔和捷徑（測試用）   /PURGE 解除安裝時一併刪除新聞資料
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

public static class Setup
{
    public const string App = "Newses", Exe = "Newses.exe", Manifest = "install.manifest";
    const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\Newses";
    const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";

    public static string Dir;
    public static bool Desktop = true, Shell = true, Purge;
    static bool silent, run;
    static int pid;

    public static string Version
    {
        get { Version v = Assembly.GetExecutingAssembly().GetName().Version; return v.Major + "." + v.Minor + "." + v.Build; }
    }

    public static bool HasPayload
    {
        get { return Assembly.GetExecutingAssembly().GetManifestResourceNames().Contains("payload.zip"); }
    }

    static string Local { get { return Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData); } }
    public static string DataDir { get { return Path.Combine(Local, App); } }

    [STAThread]
    public static int Main(string[] args)
    {
        try { return Start(args); }
        finally { DeleteSelf(); }
    }

    static int Start(string[] args)
    {
        string from = null;
        foreach (string a in args)
        {
            string u = a.ToUpperInvariant();
            if (u == "/S") silent = true;
            else if (u == "/RUN") run = true;
            else if (u == "/NODESKTOP") Desktop = false;
            else if (u == "/NOSHELL") Shell = false;
            else if (u == "/PURGE") Purge = true;
            else if (u.StartsWith("/PID=")) int.TryParse(a.Substring(5), out pid);
            else if (u.StartsWith("/DIR=")) Dir = a.Substring(5).Trim('"');
            else if (u.StartsWith("/FROM=")) from = a.Substring(6).Trim('"');
        }
        try
        {
            if (HasPayload)
            {
                Dir = Path.GetFullPath(Dir ?? Path.Combine(Local, "Programs", App));
                if (silent)
                {
                    WaitPid();
                    try { Install(delegate { }); }
                    catch (Exception e)          // 更新失敗：舊版還在，照樣打開
                    {
                        Log(e.ToString());
                        if (run && File.Exists(Path.Combine(Dir, Exe))) Launch();
                        return 1;
                    }
                    if (run) Launch();
                    return 0;
                }
            }
            else
            {
                if (from == null)                // 自己在要刪的資料夾裡：先複製到暫存資料夾再執行
                {
                    string self = Assembly.GetExecutingAssembly().Location;
                    string tmp = Path.Combine(Path.GetTempPath(), "Newses-uninstall-" + Guid.NewGuid().ToString("N").Substring(0, 8) + ".exe");
                    File.Copy(self, tmp);
                    string rest = string.Join(" ", args.Select(Quote));
                    Process.Start(new ProcessStartInfo(tmp, Quote("/FROM=" + Path.GetDirectoryName(self)) + " " + rest) { UseShellExecute = false, WorkingDirectory = Path.GetTempPath() });
                    return 0;                    // 馬上結束，自己才刪得掉
                }
                Dir = Path.GetFullPath(from);
                if (silent) { Uninstall(delegate { }); return 0; }
            }
        }
        catch (Exception e)
        {
            Log(e.ToString());
            if (!silent) MessageBox.Show(e.Message, App, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new SetupForm());
        return 0;
    }

    /// 刪掉暫存資料夾裡的這份解除安裝程式（結束後才刪得掉，所以交給 cmd 等兩秒）。
    static void DeleteSelf()
    {
        string self = Assembly.GetExecutingAssembly().Location;
        if (!Path.GetFileName(self).StartsWith("Newses-uninstall-")) return;
        try
        {
            Process.Start(new ProcessStartInfo("cmd.exe", "/c \"ping -n 4 127.0.0.1 >nul & del \"" + self + "\"\"")
                { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = Path.GetTempPath() });
        }
        catch (Exception) { }
    }

    static string Quote(string s) { return s.Contains(" ") ? "\"" + s + "\"" : s; }

    static void Log(string s)
    {
        try { File.AppendAllText(Path.Combine(Path.GetTempPath(), "Newses-setup.log"), DateTime.Now + " " + s + "\r\n"); }
        catch (Exception) { }
    }

    static void WaitPid()
    {
        if (pid == 0) return;
        try { Process.GetProcessById(pid).WaitForExit(30000); }
        catch (ArgumentException) { }            // 已經結束
    }

    public static void Launch()
    {
        Process.Start(new ProcessStartInfo(Path.Combine(Dir, Exe)) { UseShellExecute = false, WorkingDirectory = Dir });
    }

    // ---------- 關掉正在執行的 Newses（只管這個資料夾裡的） ----------

    static List<Process> Running(string dir)
    {
        string root = dir.TrimEnd('\\') + "\\";
        List<Process> found = new List<Process>();
        foreach (Process p in Process.GetProcesses())
        {
            if (p.ProcessName.Equals("Uninstall", StringComparison.OrdinalIgnoreCase)) continue;    // 正要結束的解除安裝程式
            try { if (p.MainModule.FileName.StartsWith(root, StringComparison.OrdinalIgnoreCase)) found.Add(p); }
            catch (Exception) { }                // 沒有權限看的系統程序
        }
        return found;
    }

    static void CloseApp(string dir)
    {
        if (Running(dir).Count == 0) return;
        try
        {
            Process q = Process.Start(new ProcessStartInfo(Path.Combine(dir, Exe), "--quit") { UseShellExecute = false });
            q.WaitForExit(15000);
        }
        catch (Exception) { }
        DateTime until = DateTime.Now.AddSeconds(12);
        while (DateTime.Now < until && Running(dir).Count > 0) Thread.Sleep(300);
        foreach (Process p in Running(dir))
        {
            try { p.Kill(); p.WaitForExit(5000); } catch (Exception) { }
        }
    }

    // ---------- 檔案 ----------

    static void Retry(Action act)                // 防毒軟體可能剛好在掃描，多試幾次
    {
        for (int i = 0; ; i++)
        {
            try { act(); return; }
            catch (Exception e)
            {
                if (i >= 20 || !(e is IOException || e is UnauthorizedAccessException)) throw;
                Thread.Sleep(400);
            }
        }
    }

    /// 只刪安裝時放進去的檔案；使用者自己放的東西留著。
    static void RemoveFiles(string dir)
    {
        string list = Path.Combine(dir, Manifest), root = Path.GetFullPath(dir).TrimEnd('\\') + "\\";
        if (!File.Exists(list))
        {
            if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir);
            return;
        }
        HashSet<string> dirs = new HashSet<string>();
        foreach (string rel in File.ReadAllLines(list, Encoding.UTF8))
        {
            if (rel.Length == 0) continue;
            string f = Path.GetFullPath(Path.Combine(dir, rel));
            if (!f.StartsWith(root, StringComparison.OrdinalIgnoreCase)) continue;
            if (File.Exists(f)) Retry(delegate { File.SetAttributes(f, FileAttributes.Normal); File.Delete(f); });
            for (string d = Path.GetDirectoryName(f); d.Length > root.Length - 1; d = Path.GetDirectoryName(d)) dirs.Add(d);
        }
        File.Delete(list);
        foreach (string d in dirs.OrderByDescending(x => x.Length))
            if (Directory.Exists(d) && !Directory.EnumerateFileSystemEntries(d).Any()) Directory.Delete(d);
        if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Retry(delegate { Directory.Delete(dir); });
    }

    public static void Install(Action<int> progress)
    {
        if (Directory.Exists(Dir) && Directory.EnumerateFileSystemEntries(Dir).Any() && !File.Exists(Path.Combine(Dir, Manifest)))
            throw new Exception("資料夾裡已經有其他檔案，不能安裝在這裡：\n" + Dir);
        string fresh = Dir + ".new", old = Dir + ".old";
        RemoveFiles(fresh);
        RemoveFiles(old);
        for (int i = 2; Directory.Exists(fresh); i++) fresh = Dir + ".new" + i;     // 裡面有使用者自己的檔案：不碰，換個名字
        for (int i = 2; Directory.Exists(old); i++) old = Dir + ".old" + i;

        // 先全部解壓縮到旁邊，成功了才換掉舊版；中途失敗，舊版不受影響
        List<string> names = new List<string>();
        string freshRoot = Path.GetFullPath(fresh) + "\\";
        Directory.CreateDirectory(fresh);
        try
        {
            using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
            using (ZipArchive zip = new ZipArchive(s, ZipArchiveMode.Read))
            {
                long total = Math.Max(1, zip.Entries.Sum(e => e.Length)), done = 0;
                File.WriteAllLines(Path.Combine(fresh, Manifest), zip.Entries.Select(e => e.FullName.Replace('/', '\\')), Encoding.UTF8);
                foreach (ZipArchiveEntry e in zip.Entries)
                {
                    string f = Path.GetFullPath(Path.Combine(fresh, e.FullName));
                    if (!f.StartsWith(freshRoot, StringComparison.OrdinalIgnoreCase)) throw new Exception("安裝檔損壞");
                    Directory.CreateDirectory(Path.GetDirectoryName(f));
                    e.ExtractToFile(f, true);
                    names.Add(f);
                    done += e.Length;
                    progress((int)(done * 90 / total));
                }
            }
            CloseApp(Dir);
        }
        catch (Exception)
        {
            try { RemoveFiles(fresh); } catch (Exception) { }
            throw;
        }
        bool had = Directory.Exists(Dir);
        if (had) Retry(delegate { Directory.Move(Dir, old); });
        try { Retry(delegate { Directory.Move(fresh, Dir); }); }
        catch (Exception)
        {
            if (had) Directory.Move(old, Dir);
            throw;
        }
        progress(96);
        if (had) { try { RemoveFiles(old); } catch (Exception e) { Log("old: " + e.Message); } }
        if (Shell) Register(!had);
        progress(100);
    }

    // ---------- 捷徑、登錄檔 ----------

    static string StartLink { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), App + ".lnk"); } }
    static string DesktopLink { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), App + ".lnk"); } }

    static dynamic Link(string path)
    {
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        return shell.CreateShortcut(path);
    }

    /// 桌面上同名的捷徑如果指向別的地方，不要動它。
    static bool Ours(string path)
    {
        if (!File.Exists(path)) return false;
        string target = Link(path).TargetPath;
        return string.Equals(target, Path.Combine(Dir, Exe), StringComparison.OrdinalIgnoreCase);
    }

    static void MakeLink(string path)
    {
        if (File.Exists(path) && !Ours(path)) path = Path.Combine(Path.GetDirectoryName(path), App + " 安裝版.lnk");
        dynamic l = Link(path);
        l.TargetPath = Path.Combine(Dir, Exe);
        l.WorkingDirectory = Dir;
        l.Description = "每日新聞整理";
        l.Save();
    }

    static void Register(bool first)
    {
        MakeLink(StartLink);
        if (Desktop && first) MakeLink(DesktopLink);     // 更新時不重放，使用者可能刪掉了
        using (RegistryKey k = Registry.CurrentUser.CreateSubKey(UninstallKey))
        {
            string un = Path.Combine(Dir, "Uninstall.exe");
            k.SetValue("DisplayName", App);
            k.SetValue("DisplayVersion", Version);
            k.SetValue("DisplayIcon", Path.Combine(Dir, Exe));
            k.SetValue("Publisher", App);
            k.SetValue("InstallLocation", Dir);
            k.SetValue("UninstallString", "\"" + un + "\"");
            k.SetValue("QuietUninstallString", "\"" + un + "\" /S");
            k.SetValue("NoModify", 1, RegistryValueKind.DWord);
            k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            long size = new DirectoryInfo(Dir).EnumerateFiles("*", SearchOption.AllDirectories).Sum(f => f.Length);
            k.SetValue("EstimatedSize", (int)(size / 1024), RegistryValueKind.DWord);
        }
    }

    public static void Uninstall(Action<int> progress)
    {
        if (!File.Exists(Path.Combine(Dir, Manifest))) throw new Exception("找不到安裝紀錄，沒有刪除任何東西");
        CloseApp(Dir);
        progress(30);
        if (Shell)
        {
            foreach (string l in new[] { StartLink, DesktopLink })
                foreach (string p in new[] { l, Path.Combine(Path.GetDirectoryName(l), App + " 安裝版.lnk") })
                    if (Ours(p)) File.Delete(p);
            using (RegistryKey k = Registry.CurrentUser.OpenSubKey(RunKey, true))
            {
                string v = k == null ? null : k.GetValue(App) as string;
                if (v != null && v.IndexOf(Path.Combine(Dir, Exe), StringComparison.OrdinalIgnoreCase) >= 0) k.DeleteValue(App);
            }
            Registry.CurrentUser.DeleteSubKeyTree(UninstallKey, false);
        }
        RemoveFiles(Dir);
        progress(90);
        if (Purge && File.Exists(Path.Combine(DataDir, "newses.db"))) Directory.Delete(DataDir, true);
        progress(100);
    }
}

public class SetupForm : Form
{
    readonly Label title = new Label(), info = new Label();
    readonly CheckBox check = new CheckBox();
    readonly ProgressBar bar = new ProgressBar();
    readonly Button ok = new Button(), cancel = new Button();
    readonly bool installing = Setup.HasPayload;
    bool busy, done;

    public SetupForm()
    {
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = new Font("Microsoft JhengHei UI", 9.75f);
        Text = installing ? "安裝 Newses" : "解除安裝 Newses";
        ClientSize = new Size(440, 232);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.White;
        Icon = Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location);

        PictureBox pic = new PictureBox { Bounds = new Rectangle(28, 28, 48, 48), SizeMode = PictureBoxSizeMode.Zoom, Image = new Icon(Icon, 48, 48).ToBitmap() };
        title.Font = new Font("Microsoft JhengHei UI", 15f, FontStyle.Bold);
        title.Bounds = new Rectangle(90, 24, 330, 32);
        title.Text = installing ? "Newses" : "要解除安裝 Newses 嗎？";
        info.Bounds = new Rectangle(92, 58, 330, 24);
        info.ForeColor = Color.FromArgb(92, 92, 92);
        info.Text = "版本 " + Setup.Version;
        check.Bounds = new Rectangle(92, 98, 330, 28);
        check.Text = installing ? "在桌面建立捷徑" : "同時刪除新聞、日報和設定";
        check.Checked = installing;
        if (installing && File.Exists(Path.Combine(Setup.Dir, Setup.Exe))) { check.Visible = false; info.Text += "，會換掉已安裝的版本"; }
        bar.Bounds = new Rectangle(92, 104, 320, 8);
        bar.Visible = false;

        Panel foot = new Panel { Bounds = new Rectangle(0, 168, 440, 64), BackColor = Color.FromArgb(243, 243, 243) };
        ok.Bounds = new Rectangle(216, 16, 100, 32);
        cancel.Bounds = new Rectangle(324, 16, 88, 32);
        ok.Text = installing ? "安裝" : "解除安裝";
        cancel.Text = "取消";
        foreach (Button b in new[] { ok, cancel }) { b.FlatStyle = FlatStyle.System; foot.Controls.Add(b); }
        ok.Click += delegate { Go(); };
        cancel.Click += delegate { Close(); };
        AcceptButton = ok;
        CancelButton = cancel;
        Controls.AddRange(new Control[] { pic, title, info, check, bar, foot });
        FormClosing += (s, e) => { if (busy) e.Cancel = true; };
    }

    void Go()
    {
        if (done) { Setup.Launch(); Close(); return; }
        busy = true;
        if (installing) Setup.Desktop = check.Checked; else Setup.Purge = check.Checked;
        check.Visible = false;
        bar.Visible = true;
        ok.Enabled = cancel.Enabled = false;
        title.Text = installing ? "正在安裝" : "正在解除安裝";
        Thread t = new Thread(delegate ()
        {
            string err = null;
            try
            {
                Action<int> p = n => BeginInvoke((Action)delegate { bar.Value = Math.Min(100, n); });
                if (installing) Setup.Install(p); else Setup.Uninstall(p);
            }
            catch (Exception e) { err = e.Message; }
            BeginInvoke((Action)delegate { Finish(err); });
        });
        t.SetApartmentState(ApartmentState.STA);     // 建立捷徑用的元件需要
        t.IsBackground = true;
        t.Start();
    }

    void Finish(string err)
    {
        busy = false;
        bar.Visible = false;
        cancel.Enabled = true;
        cancel.Text = "關閉";
        if (err != null)
        {
            title.Text = installing ? "沒有安裝成功" : "沒有解除安裝成功";
            info.Height = 84;
            info.Text = err;
            ok.Enabled = true;
            ok.Text = "再試一次";
            return;
        }
        title.Text = installing ? "安裝完成" : "已解除安裝";
        done = installing;
        ok.Text = "開啟 Newses";
        ok.Enabled = ok.Visible = installing;
    }
}
