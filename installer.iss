; Установщик ИИ-офиса (Inno Setup 6). Собирается кнопкой в офисе: Студия → ⚙ Офис и обновления → «Собрать установщик».
; Переменные подставляет офис: SrcDir, OutDir, AppVersion.
#define AppName "ИИ-офис"
; так зовутся файл программы и ярлыки; в окнах и в самом офисе имя прежнее
#define LinkName "AI-Office"
#ifndef AppVersion
  #define AppVersion "1"
#endif

[Setup]
AppId={{6C5CE7A1-0F1C-4E2A-9B6D-A10FF1CE0001}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=ИИ-офис
DefaultDirName={localappdata}\Programs\AIOffice
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; без вопроса «для меня или для всех»: офис хранит цеха и ролики в своей папке, в Program Files ему писать нельзя
PrivilegesRequiredOverridesAllowed=commandline
OutputDir={#OutDir}
OutputBaseFilename=AIOffice-Setup-v{#AppVersion}
SetupIconFile={#SrcDir}\setup.ico
WizardSmallImageFile={#SrcDir}\wizard_small.bmp
UninstallDisplayIcon={app}\logo.ico
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
DisableWelcomePage=yes
DisableReadyPage=yes
WizardResizable=no
DirExistsWarning=no
CloseApplications=no
; всегда проходим страницу выбора папки, иначе путь установки не показывается (а при обновлении Inno её скрывал)
DisableDirPage=no
; язык — как в Windows, меняется прямо в окне установщика (русский / українська); он же станет языком офиса
ShowLanguageDialog=no
UsePreviousLanguage=no

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "uk"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[LangOptions]
DialogFontName=Segoe UI
DialogFontSize=9
WelcomeFontName=Segoe UI Semibold
WelcomeFontSize=16

[Messages]
ru.WelcomeLabel1=Добро пожаловать в ИИ-офис
uk.WelcomeLabel1=Ласкаво просимо до ШІ-офісу
ru.WelcomeLabel2=Твоя ИИ-студия видео: агенты, цеха, монтаж и публикация — всё в одном месте.%n%nУстановка займёт пару минут. Ничего настраивать не нужно — ИИ и каналы подключишь в мастере при первом запуске.
uk.WelcomeLabel2=Твоя ШІ-студія відео: агенти, цехи, монтаж і публікація — усе в одному місці.%n%nВстановлення займе кілька хвилин. Нічого налаштовувати не потрібно — ШІ та канали підключиш у майстрі під час першого запуску.
ru.FinishedHeadingLabel=ИИ-офис установлен
uk.FinishedHeadingLabel=ШІ-офіс встановлено
ru.FinishedLabel=Всё готово. Офис откроется в отдельном окне, ярлык — на рабочем столе.
uk.FinishedLabel=Усе готово. Офіс відкриється в окремому вікні, ярлик — на робочому столі.


[CustomMessages]
ruFree=свободно %1 ГБ на %2
ukFree=вільно %1 ГБ на %2
ruWhere=Куда установить ИИ-офис?
ukWhere=Куди встановити ШІ-офіс?
ruPrep=Готовлюсь
ukPrep=Готуюся
ruCopy=Копирую файлы
ukCopy=Копіюю файли
ruPy=Ставлю Python
ukPy=Встановлюю Python
ruPyTry=Ставлю Python, попытка %1
ukPyTry=Встановлюю Python, спроба %1
ruEnv=Готовлю окружение
ukEnv=Готую середовище
ruWin=Ставлю окно программы
ukWin=Встановлюю вікно програми
ruTools=Доставляю %1
ukTools=Довстановлюю %1
ruUac=Если Windows спросит разрешение, нажми «Да».
ukUac=Якщо Windows запитає дозвіл, натисни «Так».
ruPyFail=Не получилось поставить Python для офиса.%nПодробности: %1%nПроверь интернет и запусти установщик ещё раз.
ukPyFail=Не вдалося встановити Python для офісу.%nПодробиці: %1%nПеревір інтернет і запусти встановлювач ще раз.
ruMiss=Не поставилось: %1. Офис откроется, но часть монтажа и анимации пока не заработает. Доставить можно в офисе, на складе.
ukMiss=Не встановилося: %1. Офіс відкриється, але частина монтажу й анімації поки не запрацює. Довстановити можна в офісі, на складі.
ruDone=Готово
ukDone=Готово
ruWipe=Удалить также твои цеха, ролики, агентов и настройки?%n«Нет» — оставить их в папке %1 (пригодятся при переустановке).
ukWipe=Видалити також твої цехи, ролики, агентів і налаштування?%n«Ні» — залишити їх у папці %1 (стануть у пригоді під час перевстановлення).

[Files]
; картинки окна установщика — первыми: архив сплошной, и чтобы их достать, установщик распаковывает всё, что лежит перед ними.
; Раньше они были в конце, и окно появлялось только после распаковки всей программы
Source: "{#SrcDir}\design\setup_ui\*.bmp"; Flags: dontcopy
; код программы — обновляется всегда
Source: "{#SrcDir}\*"; DestDir: "{app}"; Excludes: "settings.txt,agents.json,staff_roles.json,contacts.json,start_office.bat,tools\uv\*,installer.iss,*.pyi,\design"; Flags: recursesubdirs createallsubdirs ignoreversion
; настройки и списки — только если их ещё нет (у существующего офиса ничего не перезаписывается)
Source: "{#SrcDir}\settings.txt"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SrcDir}\agents.json"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SrcDir}\staff_roles.json"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SrcDir}\contacts.json"; DestDir: "{app}"; Flags: onlyifdoesntexist skipifsourcedoesntexist
Source: "{#SrcDir}\start_office.bat"; DestDir: "{app}"; Flags: onlyifdoesntexist
Source: "{#SrcDir}\tools\uv\*"; DestDir: "{app}\runtime\uv"; Flags: recursesubdirs ignoreversion

[InstallDelete]
; старые папки прошлых версий (роли и навыки теперь в зашифрованном пакете pk)
Type: filesandordirs; Name: "{app}\agency-agents"
Type: filesandordirs; Name: "{app}\skills"
Type: files; Name: "{app}\fix_pin.ps1"
Type: files; Name: "{app}\wizard_big.bmp"
; ярлыки со старым именем: вместо них ставятся новые
Type: files; Name: "{app}\{#AppName}.lnk"
Type: files; Name: "{autoprograms}\{#AppName}.lnk"; Check: WantStart
Type: files; Name: "{autodesktop}\{#AppName}.lnk"; Check: WantDesktop

[Dirs]
; служебные папки — скрытые: у человека в папке программы только то, что нужно для запуска
Name: "{app}\runtime"; Attribs: hidden
Name: "{app}\remotion_studio"; Attribs: hidden
Name: "{app}\pk"; Attribs: hidden
Name: "{app}\templates"; Attribs: hidden
Name: "{app}\tools"; Attribs: hidden

[Icons]
Name: "{autoprograms}\{#LinkName}"; Filename: "{app}\{#LinkName}.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\logo.ico"; AppUserModelID: "AIOffice.App"; Check: WantStart
Name: "{autodesktop}\{#LinkName}"; Filename: "{app}\{#LinkName}.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\logo.ico"; AppUserModelID: "AIOffice.App"; Check: WantDesktop

[Registry]
; автозапуск с Windows включает сам офис (Настройки → Функции офиса); при удалении программы запись убираем
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "AIOffice"; ValueType: none; Flags: uninsdeletevalue dontcreatekey

[UninstallRun]
; сначала выключаем офис
Filename: "powershell.exe"; Parameters: "-NoProfile -Command ""try {{ Invoke-WebRequest -UseBasicParsing -Method POST -TimeoutSec 5 http://127.0.0.1:8765/api/shutdown | Out-Null }} catch {{}}; Start-Sleep 3; Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -and $_.ProcessId -ne $PID -and $_.CommandLine.Contains('{app}') }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Wait-Process -Id $_.ProcessId -Timeout 10 -ErrorAction SilentlyContinue }}; Start-Sleep 1"""; Flags: runhidden waituntilterminated; RunOnceId: "StopOffice"

[UninstallDelete]
Type: files; Name: "{app}\{#LinkName}.lnk"
Type: files; Name: "{autoprograms}\{#LinkName}.lnk"
Type: files; Name: "{autodesktop}\{#LinkName}.lnk"
Type: files; Name: "{app}\*.aio_old"
Type: files; Name: "{app}\*.aio_new"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\__pycache__"

[Code]
var Lang: String;          { язык окна и офиса: ru или uk — переключается в окне, поэтому свои сообщения берём не через ActiveLanguage }

function Msg(Name: String): String;
begin
  if Lang = '' then Lang := ActiveLanguage();
  Result := CustomMessage(Lang + Name);
end;

{ Обновление поверх работающего офиса: файлы (office.ico, *.py) заняты процессом и копирование падает
  с «код 32». Поэтому перед копированием аккуратно останавливаем офис — сначала через его же API, потом
  добиваем процессы из папки установки. На чистой установке office.py ещё нет — шаг пропускается. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer; Q, AppDir, Ps: String;
begin
  Result := '';
  AppDir := ExpandConstant('{app}');
  if not FileExists(AppDir + '\office.py') then Exit;
  Q := '''';
  Ps := '-NoProfile -ExecutionPolicy Bypass -Command "'
      + 'try { Invoke-WebRequest -UseBasicParsing -Method POST -TimeoutSec 5 http://127.0.0.1:8765/api/shutdown | Out-Null } catch {}; '
      + 'Start-Sleep 2; '
      + 'Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.ProcessId -ne $PID -and $_.CommandLine.Contains(' + Q + AppDir + Q + ') } '
      + '| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; '
      + 'Start-Sleep 1"';
  Exec('powershell.exe', Ps, '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function NeedRuntime(): Boolean;
begin
  Result := not FileExists(ExpandConstant('{app}\runtime\venv\Scripts\pythonw.exe'));
end;

function RuntimeOk(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\runtime\venv\Scripts\pythonw.exe'));
end;

procedure RunLogged(Params: String; Append: Boolean);
var Code: Integer; Redir: String;
begin
  if Append then Redir := '" >> "' else Redir := '" > "';
  Exec(ExpandConstant('{cmd}'), '/c set "UV_PYTHON_INSTALL_DIR=' + ExpandConstant('{app}\runtime\python') +
       '" && set "UV_CACHE_DIR=' + ExpandConstant('{app}\runtime\cache') + '" && "' + ExpandConstant('{app}\runtime\uv\uv.exe') + '" ' + Params +
       ' --no-config > nul 2>> "' + ExpandConstant('{app}\runtime\setup.log') + '"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
end;

{ Чем открывать офис: AI-Office.exe, если она запускается (Python внутри неё ответил), иначе обычный pythonw. }
var ExeState: Integer;     { 0 — не проверяли, 1 — работает, 2 — нет }
function StartExe(): String;
var Code: Integer;
begin
  if ExeState = 0 then
  begin
    ExeState := 2;
    if Exec(ExpandConstant('{app}\{#LinkName}.exe'), '-c "import sys; sys.exit(7)"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 7) then
      ExeState := 1;
  end;
  if ExeState = 1 then Result := ExpandConstant('{app}\{#LinkName}.exe')
  else Result := ExpandConstant('{app}\runtime\venv\Scripts\pythonw.exe');
end;

function RealPython(): String;
var F: TFindRec;
begin
  Result := '';
  { настоящая папка вида cpython-3.11.14-windows-x86_64-none; папку-ссылку cpython-3.11-… Windows из установщика не открывает }
  if FindFirst(ExpandConstant('{app}\runtime\python\cpython-3.11.*'), F) then
  try
    repeat
      if FileExists(ExpandConstant('{app}\runtime\python\') + F.Name + '\python.exe') then
        Result := ExpandConstant('{app}\runtime\python\') + F.Name + '\python.exe';
    until (Result <> '') or not FindNext(F);
  finally
    FindClose(F);
  end;
end;

{ Проверяем, что venv реально ЗАПУСКАЕТСЯ. uv-трамплин (venv\Scripts\python.exe) на части машин не находит
  базовый Python и падает с «os error 2» — тогда и дочерние процессы (пакеты, ИИ-движки) не стартуют. }
function VenvWorks(): Boolean;
var Code: Integer;
begin
  Result := FileExists(ExpandConstant('{app}\runtime\venv\Scripts\python.exe'))
    and Exec(ExpandConstant('{app}\runtime\venv\Scripts\python.exe'), '-c "import sys"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code)
    and (Code = 0);
end;


{ ================= своё окно установщика ================= }
const
  RowsN = 4;            { строки хода установки: файлы, Python, окно программы, инструменты }
  BarW = 364;
var
  ImgLeft, ImgRight, BtnMain, BtnChange, Chk1, Chk2, BtnMin, BtnClose, BarBg, BarFg: TBitmapImage;
  LblPath, LblFree, LblStatus, LblPct, LblHint, LblNote, LblRu, LblUk, Hit1, Hit2, DragL: TLabel;
  RowPic: array[0..3] of TBitmapImage;
  RowSt: array[0..3] of Integer;
  Desk, StartM, DepsRun: Boolean;
  Stage, Shown, Goal, Cap, Tick, LastW: Integer;      { ход — в десятых долях процента }
  Timer: Longword;
  DepNames: String;

function ReleaseCapture(): Longint; external 'ReleaseCapture@user32.dll stdcall';
function GetSystemMetrics(nIndex: Integer): Integer; external 'GetSystemMetrics@user32.dll stdcall';
function SetTimer(Wnd: HWND; Id, Ms, Proc: Longword): Longword; external 'SetTimer@user32.dll stdcall';
function KillTimer(Wnd: HWND; Id: Longword): Longint; external 'KillTimer@user32.dll stdcall';
function DwmSetWindowAttribute(hwnd: HWND; attr: DWORD; var val: Integer; size: DWORD): Integer; external 'DwmSetWindowAttribute@dwmapi.dll stdcall delayload';

function WantDesktop(): Boolean; begin Result := Desk; end;
function WantStart(): Boolean; begin Result := StartM; end;

{ на картинках окна есть надписи — у каждого языка свои: r1.bmp / r1_uk.bmp }
function Pic(Name: String): String;
begin
  if Lang = '' then Lang := ActiveLanguage();
  if Lang = 'uk' then Result := Name + '_uk.bmp' else Result := Name + '.bmp';
end;

{ картинка достаётся из установщика, когда понадобилась, — окно открывается сразу }
procedure Load(I: TBitmapImage; Name: String);
var F: String;
begin
  F := ExpandConstant('{tmp}\') + Name;
  if not FileExists(F) then ExtractTemporaryFile(Name);
  I.Bitmap.LoadFromFile(F);
end;

function Img(Name: String; X, Y, W, H: Integer): TBitmapImage;
begin
  Result := TBitmapImage.Create(WizardForm);
  Result.Parent := WizardForm;
  Result.SetBounds(ScaleX(X), ScaleY(Y), ScaleX(W), ScaleY(H));
  Result.Stretch := True;
  if Name <> '' then Load(Result, Name);
end;

function Lbl(X, Y, W, H, Size: Integer; Bold: Boolean; Color: TColor): TLabel;
begin
  Result := TLabel.Create(WizardForm);
  Result.Parent := WizardForm;
  Result.AutoSize := False;
  Result.SetBounds(ScaleX(X), ScaleY(Y), ScaleX(W), ScaleY(H));
  Result.Transparent := True;
  Result.Font.Name := 'Segoe UI';
  if Bold then Result.Font.Name := 'Segoe UI Semibold';
  Result.Font.Size := Size;
  Result.Font.Color := Color;
  Result.Caption := '';
end;

procedure SetChk(I: TBitmapImage; On: Boolean);
begin
  if On then Load(I, 'chk_on.bmp') else Load(I, 'chk_off.bmp');
end;

procedure UpdateDir();
var D, Sh: String; Fr, Tt: Int64;
begin
  D := WizardForm.DirEdit.Text;
  if D = '' then D := ExpandConstant('{app}');
  Sh := D;
  if Length(Sh) > 32 then Sh := Copy(Sh, 1, 3) + '…' + Copy(Sh, Length(Sh) - 27, 28);
  if LblPath <> nil then LblPath.Caption := Sh;
  if (LblFree <> nil) and (Length(D) >= 2) and (D[2] = ':') and GetSpaceOnDisk64(ExtractFileDrive(D) + '\', Fr, Tt) then
    LblFree.Caption := FmtMessage(Msg('Free'), [IntToStr(Fr div 1073741824), ExtractFileDrive(D)])
  else if LblFree <> nil then LblFree.Caption := '';
end;

procedure ChangeClick(Sender: TObject);
var D: String;
begin
  D := WizardForm.DirEdit.Text;
  if BrowseForFolder(Msg('Where'), D, True) then
  begin
    if (not FileExists(AddBackslash(D) + 'office.py')) and (CompareText(ExtractFileName(RemoveBackslash(D)), 'AIOffice') <> 0) then
      D := AddBackslash(D) + 'AIOffice';
    WizardForm.DirEdit.Text := D;
    UpdateDir();
  end;
end;

procedure Chk1Click(Sender: TObject); begin Desk := not Desk; SetChk(Chk1, Desk); end;
procedure Chk2Click(Sender: TObject); begin StartM := not StartM; SetChk(Chk2, StartM); end;

procedure MinClick(Sender: TObject); begin SendMessage(WizardForm.Handle, $0112, $F020, 0); end;

procedure CloseClick(Sender: TObject);
begin
  if Stage = 3 then WizardForm.NextButton.OnClick(WizardForm.NextButton)
  else WizardForm.Close;
end;

procedure DragDown(Sender: TObject; Button: TMouseButton; Shift: TShiftState; X, Y: Integer);
begin
  ReleaseCapture();
  SendMessage(WizardForm.Handle, $00A1, 2, 0);
end;

procedure MainClick(Sender: TObject);
var Code: Integer;
begin
  if Stage = 1 then WizardForm.NextButton.OnClick(WizardForm.NextButton)
  else if Stage = 3 then
  begin
    if VenvWorks() then
      ShellExec('', StartExe(), '"' + ExpandConstant('{app}\launcher.pyw') + '"',
                ExpandConstant('{app}'), SW_SHOW, ewNoWait, Code);
    WizardForm.NextButton.OnClick(WizardForm.NextButton);
  end;
end;

{ состояние строки: 0 — ждёт, 1 — идёт, 2 — готово, 3 — не вышло }
procedure SetRow(N, St: Integer);
begin
  if (RowPic[N] = nil) or (RowSt[N] = St) then Exit;
  RowSt[N] := St;
  if St = 1 then Load(RowPic[N], 's_work.bmp')
  else if St = 2 then Load(RowPic[N], 's_ok.bmp')
  else if St = 3 then Load(RowPic[N], 's_warn.bmp')
  else Load(RowPic[N], 's_wait.bmp');
end;

procedure DrawBar();
var W: Integer;
begin
  W := ScaleX(BarW) * Shown div 1000;
  if W = LastW then Exit;
  LastW := W;
  BarFg.Width := W;
  LblPct.Caption := IntToStr(Shown div 10) + '%';
end;

{ полоса плавно догоняет настоящий ход, а пока шаг длится — медленно ползёт до его конца: видно, что установщик не завис }
procedure OnTimer(Wnd, Msg, Id, Time: Longword);
begin
  if Stage <> 2 then Exit;
  Tick := Tick + 1;
  if Shown < Goal then Shown := Shown + (Goal - Shown + 5) div 6
  else if (Shown < Cap) and (Tick mod 6 = 0) then Shown := Shown + 2;
  DrawBar();
end;

{ шаг: идёт от From до UpTo процентов }
procedure Step(From, UpTo: Integer; Txt: String);
begin
  if From * 10 > Goal then Goal := From * 10;
  Cap := UpTo * 10 - 5;
  if (Txt <> '') and (Txt <> LblStatus.Caption) then LblStatus.Caption := Txt;
  WizardForm.Update;
end;

procedure SetStage(S: Integer);
var B1: Boolean; N: Integer;
begin
  if Stage = S then Exit;
  Stage := S;
  Load(ImgRight, Pic('r' + IntToStr(S)));
  B1 := (S = 1);
  LblPath.Visible := B1; LblFree.Visible := B1; BtnChange.Visible := B1; Chk1.Visible := B1; Chk2.Visible := B1;
  Hit1.Visible := B1; Hit2.Visible := B1; LblRu.Visible := B1; LblUk.Visible := B1;
  LblStatus.Visible := (S = 2); LblPct.Visible := (S = 2); BarBg.Visible := (S = 2); BarFg.Visible := (S = 2); LblHint.Visible := (S = 2);
  for N := 0 to RowsN - 1 do RowPic[N].Visible := (S = 2);
  LblNote.Visible := (S = 3);
  BtnMain.Visible := (S <> 2);
  if S = 3 then Load(BtnMain, Pic('btn_open'));
  BtnMin.Visible := True; BtnClose.Visible := (S <> 2);
end;

procedure SetLang(L: String);
begin
  Lang := L;
  LblRu.Font.Color := $ACA3A3; LblUk.Font.Color := $ACA3A3;
  if L = 'uk' then LblUk.Font.Color := clWhite else LblRu.Font.Color := clWhite;
  Load(ImgLeft, Pic('left')); Load(ImgRight, Pic('r1'));
  Load(BtnChange, Pic('btn_change')); Load(BtnMain, Pic('btn_install'));
  LblHint.Caption := Msg('Uac');
  UpdateDir();
end;

procedure RuClick(Sender: TObject); begin SetLang('ru'); end;
procedure UkClick(Sender: TObject); begin SetLang('uk'); end;

procedure InitializeWizard();
var Pref, N: Integer;
begin
  Desk := True; StartM := True; LastW := -1;
  WizardForm.BorderStyle := bsNone;
  WizardForm.Color := $100E0E;
  WizardForm.ClientWidth := ScaleX(880);
  WizardForm.ClientHeight := ScaleY(544);
  WizardForm.Left := (GetSystemMetrics(0) - WizardForm.Width) div 2;
  WizardForm.Top := (GetSystemMetrics(1) - WizardForm.Height) div 2;
  WizardForm.OuterNotebook.Visible := False;
  WizardForm.Bevel.Visible := False;
  WizardForm.NextButton.Top := -1000; WizardForm.BackButton.Top := -1000; WizardForm.CancelButton.Top := -1000;
  try
    Pref := 2;
    DwmSetWindowAttribute(WizardForm.Handle, 33, Pref, 4);
  except
  end;

  ImgLeft := Img(Pic('left'), 0, 0, 436, 544);
  ImgRight := Img('', 436, 0, 444, 544);
  DragL := Lbl(0, 0, 790, 50, 9, False, clWhite);
  DragL.OnMouseDown := @DragDown;
  BtnMin := Img('w_min.bmp', 800, 14, 32, 32); BtnMin.OnClick := @MinClick; BtnMin.Cursor := crHand;
  BtnClose := Img('w_close.bmp', 838, 14, 32, 32); BtnClose.OnClick := @CloseClick; BtnClose.Cursor := crHand;

  LblRu := Lbl(476, 22, 62, 20, 9, False, clWhite); LblRu.Caption := 'Русский'; LblRu.OnClick := @RuClick; LblRu.Cursor := crHand;
  LblUk := Lbl(544, 22, 90, 20, 9, False, clWhite); LblUk.Caption := 'Українська'; LblUk.OnClick := @UkClick; LblUk.Cursor := crHand;

  LblFree := Lbl(620, 219, 220, 18, 9, False, $ACA3A3);
  LblFree.Alignment := taRightJustify;
  LblPath := Lbl(492, 258, 234, 22, 10, True, clWhite);
  BtnChange := Img(Pic('btn_change'), 734, 251, 96, 34); BtnChange.OnClick := @ChangeClick; BtnChange.Cursor := crHand;
  Chk1 := Img('chk_on.bmp', 476, 317, 22, 22); Chk1.OnClick := @Chk1Click; Chk1.Cursor := crHand;
  Chk2 := Img('chk_on.bmp', 476, 349, 22, 22); Chk2.OnClick := @Chk2Click; Chk2.Cursor := crHand;
  Hit1 := Lbl(500, 316, 300, 24, 9, False, clWhite); Hit1.OnClick := @Chk1Click; Hit1.Cursor := crHand;
  Hit2 := Lbl(500, 348, 300, 24, 9, False, clWhite); Hit2.OnClick := @Chk2Click; Hit2.Cursor := crHand;

  LblStatus := Lbl(476, 184, 300, 22, 10, False, $D8D2D2);
  LblPct := Lbl(780, 184, 60, 22, 10, True, clWhite);
  LblPct.Alignment := taRightJustify;
  BarBg := Img('bar_bg.bmp', 476, 218, BarW, 8);
  BarFg := Img('bar_fg.bmp', 476, 218, BarW, 8);
  for N := 0 to RowsN - 1 do
  begin
    RowPic[N] := Img('s_wait.bmp', 494, 287 + N * 34, 18, 18);
    RowSt[N] := 0;
  end;
  LblHint := Lbl(476, 470, BarW, 20, 9, False, $ACA3A3);
  LblNote := Lbl(476, 358, BarW, 84, 9, False, $5CC8F6);
  LblNote.WordWrap := True;

  BtnMain := Img(Pic('btn_install'), 476, 452, 364, 56); BtnMain.OnClick := @MainClick; BtnMain.Cursor := crHand;
  SetStage(1);
  SetLang(Lang);
  Timer := SetTimer(0, 0, 120, CreateCallback(@OnTimer));
end;

procedure DeinitializeSetup();
begin
  if Timer <> 0 then KillTimer(0, Timer);
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  WizardForm.NextButton.Top := -1000; WizardForm.BackButton.Top := -1000; WizardForm.CancelButton.Top := -1000;
  if CurPageID = wpSelectDir then begin SetStage(1); UpdateDir(); end
  else if (CurPageID = wpInstalling) or (CurPageID = wpPreparing) then
  begin
    SetStage(2);
    SetRow(0, 1);
    Step(1, 5, Msg('Prep'));
  end
  else if CurPageID = wpFinished then SetStage(3);
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  if MaxProgress > 0 then Step(5 + CurProgress div (MaxProgress div 30 + 1), 36, Msg('Copy'));
end;

{ Ярлык создаём и из кода — гарантированно, уже на рабочий pythonw. Перезаписывает тот же путь, что и [Icons], без дублей. }
procedure MakeLnk(LnkPath: String);
var Sh, Lnk: Variant;
begin
  try
    Sh := CreateOleObject('WScript.Shell');
    Lnk := Sh.CreateShortcut(LnkPath);
    Lnk.TargetPath := StartExe();
    Lnk.Arguments := '"' + ExpandConstant('{app}\launcher.pyw') + '"';
    Lnk.WorkingDirectory := ExpandConstant('{app}');
    Lnk.IconLocation := ExpandConstant('{app}\logo.ico');
    Lnk.Save;
  except
  end;
end;

procedure SetupRuntime();
var N, Code: Integer; Py: String; Cfg: TArrayOfString;
begin
  SetRow(0, 2); SetRow(1, 1);
  DeleteFile(ExpandConstant('{app}\runtime\setup.log'));
  { 1) сам Python (uv ставит управляемый 3.11) }
  Py := RealPython();
  for N := 1 to 3 do
  begin
    if Py <> '' then Break;
    if N = 1 then Step(36, 60, Msg('Py')) else Step(36, 60, FmtMessage(Msg('PyTry'), [IntToStr(N)]));
    RunLogged('python install 3.11 --no-bin', True);
    Py := RealPython();
  end;
  { 2) окружение. Сначала быстрый uv venv; если его трамплин не запускается (os error 2) —
       пересобираем штатным python -m venv: он кладёт настоящий python.exe без трамплина и работает везде. }
  if (Py <> '') and not VenvWorks() then
  begin
    Step(60, 68, Msg('Env'));
    RunLogged('venv --seed --python "' + Py + '" "' + ExpandConstant('{app}\runtime\venv') + '"', True);
    if not VenvWorks() then
    begin
      DelTree(ExpandConstant('{app}\runtime\venv'), True, True, True);
      Exec(Py, '-m venv "' + ExpandConstant('{app}\runtime\venv') + '"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
    end;
  end;
  { подстраховка pyvenv.cfg — путь к настоящей папке Python (а не к папке-ссылке cpython-3.11-…) }
  if VenvWorks() and (Py <> '') then
  begin
    { именно UTF-8: так его читает Python. В кодировке Windows офис не ставился, если имя пользователя написано по-русски }
    SetArrayLength(Cfg, 4);
    Cfg[0] := 'home = ' + ExtractFileDir(Py);
    Cfg[1] := 'implementation = CPython';
    Cfg[2] := 'version_info = 3.11';
    Cfg[3] := 'include-system-site-packages = false';
    SaveStringsToUTF8FileWithoutBOM(ExpandConstant('{app}\runtime\venv\pyvenv.cfg'), Cfg, False);
  end;
  if VenvWorks() then SetRow(1, 2) else SetRow(1, 3);
  { 3) окно программы. Связь оборвалась — пробуем ещё раз }
  SetRow(2, 1);
  for N := 1 to 3 do
  begin
    if not VenvWorks() or DirExists(ExpandConstant('{app}\runtime\venv\Lib\site-packages\webview')) then Break;
    Step(68, 84, Msg('Win'));
    RunLogged('pip install --python "' + ExpandConstant('{app}\runtime\venv\Scripts\python.exe') + '" pywebview pystray pillow', True);
  end;
  if DirExists(ExpandConstant('{app}\runtime\venv\Lib\site-packages\webview')) then SetRow(2, 2) else SetRow(2, 3);
  { 4) ярлыки — гарантированно, уже на рабочий Python }
  if VenvWorks() then
  begin
    { в папке программы запускается сама AI-Office.exe; ярлык рядом нужен, только если её запретил антивирус }
    if StartExe() <> ExpandConstant('{app}\{#LinkName}.exe') then MakeLnk(ExpandConstant('{app}\{#LinkName}.lnk'));
    if WantStart() then MakeLnk(ExpandConstant('{autoprograms}\{#LinkName}.lnk'));
    if WantDesktop() then MakeLnk(ExpandConstant('{autodesktop}\{#LinkName}.lnk'));
  end;
  if not VenvWorks() then
    SuppressibleMsgBox(FmtMessage(Msg('PyFail'), [ExpandConstant('{app}\runtime\setup.log')]), mbError, MB_OK, IDOK);
end;

function NotFound(Exe: String): Boolean;
var Code: Integer;
begin
  Result := not (Exec(ExpandConstant('{cmd}'), '/c where ' + Exe + ' >nul 2>nul', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0));
end;

function HasWinget(): Boolean;
var Code: Integer;
begin
  Result := Exec(ExpandConstant('{cmd}'), '/c where winget >nul 2>nul', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

{ WebView2 Runtime: на Win 11 встроен, на части Win 10 его нет — нужен для своего окна программы }
function WebView2Missing(): Boolean;
begin
  Result := not (
    RegKeyExists(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
    RegKeyExists(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
    RegKeyExists(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'));
end;

{ Инструменты (WebView2, ffmpeg, Node.js, Git) ставит winget. Запускаем его в фоне сразу, вместе с копированием файлов: пока
  скачивается Python, скачиваются и они. Готово — рядом появляется файл <имя>.ok, всё закончено — all.ok. }
procedure AddDep(var T: String; Missing: Boolean; Name, Id: String);
begin
  if not Missing then Exit;
  DepNames := DepNames + Name + '|';
  { «уже стоит» winget считает ошибкой — тогда смотрим, есть ли программа на ПК. Коды ошибок у него отрицательные: сравниваем с нулём }
  T := T + 'winget install --id ' + Id + ' -e --silent --accept-package-agreements --accept-source-agreements >> deps.log 2>&1' + #13#10
         + 'if not "%ERRORLEVEL%"=="0" winget list --id ' + Id + ' -e --accept-source-agreements >> deps.log 2>&1' + #13#10
         + 'if "%ERRORLEVEL%"=="0" echo ok>' + Name + '.ok' + #13#10;
end;

procedure StartDeps();
var T: String; Code: Integer;
begin
  if ExpandConstant('{param:nodeps|0}') = '1' then Exit;          { проверка сборки: без инструментов }
  T := '';
  AddDep(T, WebView2Missing(), 'WebView2', 'Microsoft.EdgeWebView2Runtime');
  AddDep(T, NotFound('ffmpeg'), 'ffmpeg', 'Gyan.FFmpeg');
  AddDep(T, NotFound('node'), 'Node.js', 'OpenJS.NodeJS.LTS');
  AddDep(T, NotFound('git'), 'Git', 'Git.Git');
  if (T = '') or not HasWinget() then Exit;
  SaveStringToFile(ExpandConstant('{tmp}\deps.cmd'), '@echo off' + #13#10 + 'cd /d "%~dp0"' + #13#10 + T + 'echo ok>all.ok' + #13#10, False);
  DepsRun := Exec(ExpandConstant('{cmd}'), '/c "' + ExpandConstant('{tmp}\deps.cmd') + '"', ExpandConstant('{tmp}'), SW_HIDE, ewNoWait, Code);
  if DepsRun then SetRow(3, 1);
end;

{ чего ещё нет: список имён через запятую }
function DepsLeft(FirstOnly: Boolean): String;
var L, X: String; P: Integer;
begin
  Result := '';
  L := DepNames;
  while L <> '' do
  begin
    P := Pos('|', L);
    X := Copy(L, 1, P - 1);
    L := Copy(L, P + 1, Length(L));
    if not FileExists(ExpandConstant('{tmp}\') + X + '.ok') then
    begin
      if Result <> '' then Result := Result + ', ';
      Result := Result + X;
      if FirstOnly then Exit;
    end;
  end;
end;

procedure FinishDeps();
var N, Code: Integer; X: String;
begin
  if DepsRun then
    for N := 1 to 2400 do                         { большие файлы на слабом интернете: ждём до 40 минут }
    begin
      if FileExists(ExpandConstant('{tmp}\all.ok')) then Break;
      Step(84, 99, FmtMessage(Msg('Tools'), [DepsLeft(True)]));
      Exec(ExpandConstant('{sys}\ping.exe'), '-n 2 127.0.0.1', '', SW_HIDE, ewWaitUntilTerminated, Code);      { секунда ожидания, окно при этом живое }
    end;
  if DepsRun then CopyFile(ExpandConstant('{tmp}\deps.log'), ExpandConstant('{app}\runtime\deps.log'), False);
  X := DepsLeft(False);
  if X = '' then SetRow(3, 2)
  else begin SetRow(3, 3); LblNote.Caption := FmtMessage(Msg('Miss'), [X]); end;
end;

procedure HideClutter;
var rc: Integer;
begin
  { В папке программы человеку видны только AI-Office.exe, значок, settings.txt и ПРОЧТИ.txt — остальное прячем }
  Exec(ExpandConstant('{cmd}'),
    '/c attrib +h +s "{app}\*.py" "{app}\*.pyc" "{app}\*.pyd" "{app}\*.pyw" "{app}\*.pyi" "{app}\*.html" '
    + '"{app}\*.mjs" "{app}\*.bmp" "{app}\*.ico" "{app}\*.png" "{app}\*.json" "{app}\*.bat" '
    + '"{app}\license_public.txt" "{app}\license_server.txt" "{app}\revoked.json" 2>nul & '
    + 'attrib -h -s "{app}\settings.txt" "{app}\ПРОЧТИ.txt" "{app}\logo.ico" 2>nul',
    '', SW_HIDE, ewWaitUntilTerminated, rc);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then StartDeps();
  if CurStep = ssPostInstall then
  begin
    SaveStringToFile(ExpandConstant('{app}\runtime\install_lang.txt'), Lang, False);
    SetupRuntime();
    FinishDeps();
    HideClutter();
    Step(100, 100, Msg('Done'));
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    if SuppressibleMsgBox(FmtMessage(Msg('Wipe'), [ExpandConstant('{app}')]),
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DelTree(ExpandConstant('{app}'), True, True, True);
end;
