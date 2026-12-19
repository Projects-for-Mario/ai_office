# Fix taskbar pin identity for ИИ-офис: proper icon + AppUserModelID on the shortcut.
$ErrorActionPreference = 'SilentlyContinue'
$base = $PSScriptRoot
if (-not $base) { $base = Split-Path -Parent $MyInvocation.MyCommand.Path }
$ico  = Join-Path $base 'office.ico'
$pyw  = Join-Path $base 'runtime\venv\Scripts\pythonw.exe'
$lp   = Join-Path $base 'launcher.pyw'
$aumid = 'AIOffice.App'

if (-not (Test-Path $ico)) { Write-Output "NO_ICON:$ico"; }

# C# helper to set System.AppUserModel.ID on a .lnk via IPropertyStore
$cs = @'
using System;
using System.Runtime.InteropServices;
public static class LnkAumid {
  [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IShellLinkW {
    void GetPath([Out] System.Text.StringBuilder f, int c, IntPtr d, int fl);
    void GetIDList(out IntPtr ppidl); void SetIDList(IntPtr pidl);
    void GetDescription([Out] System.Text.StringBuilder n, int c); void SetDescription(string n);
    void GetWorkingDirectory([Out] System.Text.StringBuilder d, int c); void SetWorkingDirectory(string d);
    void GetArguments([Out] System.Text.StringBuilder a, int c); void SetArguments(string a);
    void GetHotkey(out short h); void SetHotkey(short h);
    void GetShowCmd(out int s); void SetShowCmd(int s);
    void GetIconLocation([Out] System.Text.StringBuilder i, int c, out int ix); void SetIconLocation(string i, int ix);
    void SetRelativePath(string p, int r); void Resolve(IntPtr h, int fl); void SetPath(string p);
  }
  [ComImport, Guid("0000010b-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPersistFile { void GetClassID(out Guid c); [PreserveSig] int IsDirty();
    void Load(string f, int m); void Save(string f, [MarshalAs(UnmanagedType.Bool)] bool r);
    void SaveCompleted(string f); void GetCurFile([Out] System.Text.StringBuilder f); }
  [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore { void GetCount(out uint c); void GetAt(uint i, out PROPERTYKEY k);
    void GetValue(ref PROPERTYKEY k, out PROPVARIANT v); void SetValue(ref PROPERTYKEY k, ref PROPVARIANT v);
    void Commit(); }
  [StructLayout(LayoutKind.Sequential)] struct PROPERTYKEY { public Guid fmtid; public uint pid; }
  [StructLayout(LayoutKind.Sequential)] struct PROPVARIANT { public ushort vt; ushort r1, r2, r3; public IntPtr p; public IntPtr p2; }
  [DllImport("ole32.dll")] static extern int PropVariantClear(ref PROPVARIANT pv);
  [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class ShellLink {}

  public static void Set(string lnk, string aumid) {
    var sl = (IShellLinkW)new ShellLink();
    var pf = (IPersistFile)sl;
    pf.Load(lnk, 2); // STGM_READWRITE
    var ps = (IPropertyStore)sl;
    var key = new PROPERTYKEY();
    key.fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"); key.pid = 5; // System.AppUserModel.ID
    var pv = new PROPVARIANT();
    pv.vt = 31; // VT_LPWSTR
    pv.p = Marshal.StringToCoTaskMemUni(aumid);
    ps.SetValue(ref key, ref pv);
    ps.Commit();
    PropVariantClear(ref pv);
    pf.Save(lnk, true);
  }
}
'@
Add-Type -TypeDefinition $cs -Language CSharp | Out-Null

function Fix-Lnk([string]$path) {
  $w = New-Object -ComObject WScript.Shell
  $s = $w.CreateShortcut($path)
  $s.TargetPath = $pyw
  $s.Arguments  = '"' + $lp + '"'
  $s.WorkingDirectory = $base
  $s.IconLocation = $ico + ',0'
  $s.Save()
  try { [LnkAumid]::Set($path, $aumid); Write-Output "AUMID_OK:$path" } catch { Write-Output ("AUMID_FAIL:" + $path + ":" + $_.Exception.Message) }
}

$targets = @()
$desktop = [Environment]::GetFolderPath('Desktop')
$startmenu = (Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs')
foreach ($root in @($desktop, $startmenu, "$env:PUBLIC\Desktop", "$env:ProgramData\Microsoft\Windows\Start Menu\Programs")) {
  Get-ChildItem -Path $root -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'фис|AIOffice|офис' } | ForEach-Object { $targets += $_.FullName }
}

# Ensure a Start Menu shortcut named ИИ-офис exists
$smLnk = Join-Path $startmenu 'ИИ-офис.lnk'
if (-not ($targets -contains $smLnk) -and -not (Test-Path $smLnk)) { $targets += $smLnk }

$targets = $targets | Select-Object -Unique
foreach ($t in $targets) { Fix-Lnk $t }
Write-Output ("DONE count=" + $targets.Count)
$targets | ForEach-Object { Write-Output ("LNK:" + $_) }
