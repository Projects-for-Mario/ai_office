; Установщик ИИ-офиса (Inno Setup 6). Собирается кнопкой в офисе: Студия → ⚙ Офис и обновления → «Собрать установщик».
; Переменные подставляет офис: SrcDir, OutDir, AppVersion.
#define AppName "ИИ-офис"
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
PrivilegesRequiredOverridesAllowed=dialog
OutputDir={#OutDir}
OutputBaseFilename=AIOffice-Setup-v{#AppVersion}
SetupIconFile={#SrcDir}\setup.ico
WizardSmallImageFile={#SrcDir}\wizard_small.bmp
WizardImageFile={#SrcDir}\wizard_big.bmp
UninstallDisplayIcon={app}\office.ico
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
DisableWelcomePage=yes
DisableReadyPage=yes
WizardResizable=no
DirExistsWarning=no
CloseApplications=no
; всегда проходим страницу выбора папки, иначе путь установки не показывается (а при обновлении Inno её скрывал)
DisableDirPage=no
; язык установщика и самого офиса: первым окном — выбор (предложен язык Windows)
ShowLanguageDialog=yes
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
ru.StWebView=Готовлю окно программы (WebView2)…
uk.StWebView=Готую вікно програми (WebView2)…
ru.StFfmpeg=Ставлю ffmpeg (монтаж видео)…
uk.StFfmpeg=Встановлюю ffmpeg (монтаж відео)…
ru.StNode=Ставлю Node.js (анимация)…
uk.StNode=Встановлюю Node.js (анімація)…
ru.StGit=Ставлю Git (без него ИИ-сотрудники цехов не могут запускать скрипты)…
uk.StGit=Встановлюю Git (без нього ШІ-співробітники цехів не можуть запускати скрипти)…
ru.Free=свободно %1 ГБ на %2
uk.Free=вільно %1 ГБ на %2
ru.Where=Куда установить ИИ-офис?
uk.Where=Куди встановити ШІ-офіс?
ru.Prep=Готовлюсь…
uk.Prep=Готуюся…
ru.Copy=Копирую файлы…
uk.Copy=Копіюю файли…
ru.PyTry=Ставлю Python для офиса (попытка %1)…
uk.PyTry=Встановлюю Python для офісу (спроба %1)…
ru.Py=Ставлю Python для офиса… (1–2 минуты)
uk.Py=Встановлюю Python для офісу… (1–2 хвилини)
ru.Env=Готовлю окружение…
uk.Env=Готую середовище…
ru.Win=Ставлю окно программы…
uk.Win=Встановлюю вікно програми…
ru.PyFail=Не получилось поставить Python для офиса.%nПодробности: %1%nПроверь интернет и запусти установщик ещё раз.
uk.PyFail=Не вдалося встановити Python для офісу.%nПодробиці: %1%nПеревір інтернет і запусти встановлювач ще раз.
ru.MissF=• ffmpeg (ffmpeg.org) — для монтажа видео
uk.MissF=• ffmpeg (ffmpeg.org) — для монтажу відео
ru.MissN=• Node.js LTS (nodejs.org) — для анимации и редактора
uk.MissN=• Node.js LTS (nodejs.org) — для анімації та редактора
ru.MissG=• Git (git-scm.com) — без него ИИ-сотрудники цехов не могут запускать скрипты (озвучка, монтаж)
uk.MissG=• Git (git-scm.com) — без нього ШІ-співробітники цехів не можуть запускати скрипти (озвучення, монтаж)
ru.Miss=ИИ-офис установлен и будет работать. Но на этом компьютере нет winget (встроенного установщика Windows), поэтому поставь, пожалуйста, вручную:%n%n%1%nБез них базовая работа идёт, но часть функций (видеомонтаж, анимация) будет недоступна.
uk.Miss=ШІ-офіс встановлено, і він працюватиме. Але на цьому комп’ютері немає winget (вбудованого встановлювача Windows), тому встанови, будь ласка, вручну:%n%n%1%nБез них базова робота йде, але частина функцій (відеомонтаж, анімація) буде недоступна.
ru.Done=Готово
uk.Done=Готово
ru.Wipe=Удалить также твои цеха, ролики, агентов и настройки?%n«Нет» — оставить их в папке %1 (пригодятся при переустановке).
uk.Wipe=Видалити також твої цехи, ролики, агентів і налаштування?%n«Ні» — залишити їх у папці %1 (стануть у пригоді під час перевстановлення).

[Files]
; код программы — обновляется всегда
Source: "{#SrcDir}\*"; DestDir: "{app}"; Excludes: "settings.txt,agents.json,staff_roles.json,contacts.json,start_office.bat,tools\uv\*,installer.iss,*.pyi,\design"; Flags: recursesubdirs createallsubdirs ignoreversion
; настройки и списки — только если их ещё нет (у существующего офиса ничего не перезаписывается)
Source: "{#SrcDir}\settings.txt"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SrcDir}\agents.json"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SrcDir}\staff_roles.json"; DestDir: "{app}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "{#SrcDir}\contacts.json"; DestDir: "{app}"; Flags: onlyifdoesntexist skipifsourcedoesntexist
Source: "{#SrcDir}\start_office.bat"; DestDir: "{app}"; Flags: onlyifdoesntexist
Source: "{#SrcDir}\tools\uv\*"; DestDir: "{app}\runtime\uv"; Flags: recursesubdirs ignoreversion

; картинки окна установщика (во временную папку)
Source: "{#SrcDir}\design\setup_ui\*.bmp"; Flags: dontcopy

[InstallDelete]
; старые папки прошлых версий (роли и навыки теперь в зашифрованном пакете pk)
Type: filesandordirs; Name: "{app}\agency-agents"
Type: filesandordirs; Name: "{app}\skills"

[Dirs]
; служебные папки — скрытые: у человека в папке программы только то, что нужно для запуска
Name: "{app}\runtime"; Attribs: hidden
Name: "{app}\remotion_studio"; Attribs: hidden
Name: "{app}\pk"; Attribs: hidden
Name: "{app}\templates"; Attribs: hidden
Name: "{app}\tools"; Attribs: hidden

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\runtime\venv\Scripts\pythonw.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\office.ico"; AppUserModelID: "AIOffice.App"; Check: WantStart
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\runtime\venv\Scripts\pythonw.exe"; Parameters: """{app}\launcher.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\office.ico"; AppUserModelID: "AIOffice.App"; Check: WantDesktop

[Registry]
; автозапуск с Windows включает сам офис (Настройки → Функции офиса); при удалении программы запись убираем
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "AIOffice"; ValueType: none; Flags: uninsdeletevalue dontcreatekey

[Run]
; свой Python 3.11 ставится в [Code] (ssPostInstall) с логом и повтором
Filename: "{cmd}"; Parameters: "/c winget install --id Microsoft.EdgeWebView2Runtime -e --silent --accept-package-agreements --accept-source-agreements"; StatusMsg: "{cm:StWebView}"; Flags: runhidden waituntilterminated; Check: NeedWebView2
Filename: "{cmd}"; Parameters: "/c winget install --id Gyan.FFmpeg -e --silent --accept-package-agreements --accept-source-agreements"; StatusMsg: "{cm:StFfmpeg}"; Flags: runhidden waituntilterminated; Check: NeedFfmpeg
Filename: "{cmd}"; Parameters: "/c winget install --id OpenJS.NodeJS.LTS -e --silent --accept-package-agreements --accept-source-agreements"; StatusMsg: "{cm:StNode}"; Flags: runhidden waituntilterminated; Check: NeedNode
Filename: "{cmd}"; Parameters: "/c winget install --id Git.Git -e --silent --accept-package-agreements --accept-source-agreements"; StatusMsg: "{cm:StGit}"; Flags: runhidden waituntilterminated; Check: NeedGit
; ИИ (Claude, ChatGPT, Gemini…) выбирается и подключается в мастере при первом запуске
; запуск — кнопкой «Открыть ИИ-офис» в окне установщика

[UninstallRun]
; сначала выключаем офис
Filename: "powershell.exe"; Parameters: "-NoProfile -Command ""try {{ Invoke-WebRequest -UseBasicParsing -Method POST -TimeoutSec 5 http://127.0.0.1:8765/api/shutdown | Out-Null }} catch {{}}; Start-Sleep 3; Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{app}') }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}"""; Flags: runhidden waituntilterminated; RunOnceId: "StopOffice"

[UninstallDelete]
Type: files; Name: "{app}\{#AppName}.lnk"
Type: filesandordirs; Name: "{app}\runtime"
Type: filesandordirs; Name: "{app}\__pycache__"

[Code]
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
      + 'Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.Contains(' + Q + AppDir + Q + ') } '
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
var
  ImgLeft, ImgRight, BtnMain, BtnChange, Chk1, Chk2, BtnMin, BtnClose, BarBg, BarFg: TBitmapImage;
  LblPath, LblFree, LblStatus, LblPct, Hit1, Hit2, DragL: TLabel;
  Desk, StartM: Boolean;
  Stage, LastP: Integer;

function ReleaseCapture(): Longint; external 'ReleaseCapture@user32.dll stdcall';
function GetSystemMetrics(nIndex: Integer): Integer; external 'GetSystemMetrics@user32.dll stdcall';
function DwmSetWindowAttribute(hwnd: HWND; attr: DWORD; var val: Integer; size: DWORD): Integer; external 'DwmSetWindowAttribute@dwmapi.dll stdcall delayload';

function WantDesktop(): Boolean; begin Result := Desk; end;
function WantStart(): Boolean; begin Result := StartM; end;

{ на картинках окна есть надписи — у каждого языка свои: r1.bmp / r1_uk.bmp }
function Pic(Name: String): String;
begin
  if ActiveLanguage() = 'uk' then Result := Name + '_uk.bmp' else Result := Name + '.bmp';
end;

function Img(Name: String; X, Y, W, H: Integer): TBitmapImage;
begin
  Result := TBitmapImage.Create(WizardForm);
  Result.Parent := WizardForm;
  Result.SetBounds(ScaleX(X), ScaleY(Y), ScaleX(W), ScaleY(H));
  Result.Stretch := True;
  if Name <> '' then Result.Bitmap.LoadFromFile(ExpandConstant('{tmp}\') + Name);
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
  if On then I.Bitmap.LoadFromFile(ExpandConstant('{tmp}\chk_on.bmp'))
  else I.Bitmap.LoadFromFile(ExpandConstant('{tmp}\chk_off.bmp'));
end;

procedure UpdateDir();
var D, Sh: String; Fr, Tt: Int64;
begin
  D := WizardForm.DirEdit.Text;
  if D = '' then D := ExpandConstant('{app}');
  Sh := D;
  if Length(Sh) > 30 then Sh := Copy(Sh, 1, 3) + '…' + Copy(Sh, Length(Sh) - 25, 26);
  if LblPath <> nil then LblPath.Caption := Sh;
  if (LblFree <> nil) and (Length(D) >= 2) and (D[2] = ':') and GetSpaceOnDisk64(ExtractFileDrive(D) + '\', Fr, Tt) then
    LblFree.Caption := FmtMessage(CustomMessage('Free'), [IntToStr(Fr div 1073741824), ExtractFileDrive(D)])
  else if LblFree <> nil then LblFree.Caption := '';
end;

procedure ChangeClick(Sender: TObject);
var D: String;
begin
  D := WizardForm.DirEdit.Text;
  if BrowseForFolder(CustomMessage('Where'), D, True) then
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
      ShellExec('', ExpandConstant('{app}\runtime\venv\Scripts\pythonw.exe'), '"' + ExpandConstant('{app}\launcher.pyw') + '"',
                ExpandConstant('{app}'), SW_SHOW, ewNoWait, Code);
    WizardForm.NextButton.OnClick(WizardForm.NextButton);
  end;
end;

procedure SetStage(S: Integer);
var B1: Boolean;
begin
  Stage := S;
  ImgRight.Bitmap.LoadFromFile(ExpandConstant('{tmp}\' + Pic('r' + IntToStr(S))));
  B1 := (S = 1);
  LblPath.Visible := B1; LblFree.Visible := B1; BtnChange.Visible := B1; Chk1.Visible := B1; Chk2.Visible := B1;
  Hit1.Visible := B1; Hit2.Visible := B1;
  LblStatus.Visible := (S = 2); LblPct.Visible := (S = 2); BarBg.Visible := (S = 2); BarFg.Visible := (S = 2);
  BtnMain.Visible := (S <> 2);
  if S = 3 then BtnMain.Bitmap.LoadFromFile(ExpandConstant('{tmp}\' + Pic('btn_open')));
  BtnMin.Visible := True; BtnClose.Visible := (S <> 2);
end;

procedure SetProgress(P: Integer; Txt: String);
begin
  if P < 2 then P := 2;
  if P > 100 then P := 100;
  if (P = LastP) and ((Txt = '') or (Txt = LblStatus.Caption)) then Exit;
  LastP := P;
  BarFg.Width := ScaleX(324) * P div 100;
  LblPct.Caption := IntToStr(P) + '%';
  if (Txt <> '') and (Txt <> LblStatus.Caption) then LblStatus.Caption := Txt;
  WizardForm.Update;
end;

procedure InitializeWizard();
var Pref: Integer;
begin
  ExtractTemporaryFile(Pic('left'));
  ExtractTemporaryFile(Pic('r1'));
  ExtractTemporaryFile(Pic('r2'));
  ExtractTemporaryFile(Pic('r3'));
  ExtractTemporaryFile(Pic('btn_install'));
  ExtractTemporaryFile(Pic('btn_open'));
  ExtractTemporaryFile(Pic('btn_change'));
  ExtractTemporaryFile('chk_on.bmp');
  ExtractTemporaryFile('chk_off.bmp');
  ExtractTemporaryFile('w_close.bmp');
  ExtractTemporaryFile('w_min.bmp');
  ExtractTemporaryFile('bar_bg.bmp');
  ExtractTemporaryFile('bar_fg.bmp');
  Desk := True; StartM := True;
  WizardForm.BorderStyle := bsNone;
  WizardForm.Color := $1D1315;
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
  ImgRight := Img(Pic('r1'), 436, 0, 444, 544);
  DragL := Lbl(0, 0, 790, 50, 9, False, clWhite);
  DragL.OnMouseDown := @DragDown;
  BtnMin := Img('w_min.bmp', 800, 14, 32, 32); BtnMin.OnClick := @MinClick; BtnMin.Cursor := crHand;
  BtnClose := Img('w_close.bmp', 838, 14, 32, 32); BtnClose.OnClick := @CloseClick; BtnClose.Cursor := crHand;

  LblFree := Lbl(600, 220, 240, 18, 9, False, $AE92A0);
  LblFree.Alignment := taRightJustify;
  LblPath := Lbl(522, 257, 214, 22, 10, True, clWhite);
  BtnChange := Img(Pic('btn_change'), 740, 251, 96, 34); BtnChange.OnClick := @ChangeClick; BtnChange.Cursor := crHand;
  Chk1 := Img('chk_on.bmp', 476, 309, 22, 22); Chk1.OnClick := @Chk1Click; Chk1.Cursor := crHand;
  Chk2 := Img('chk_on.bmp', 688, 309, 22, 22); Chk2.OnClick := @Chk2Click; Chk2.Cursor := crHand;
  Hit1 := Lbl(500, 308, 170, 24, 9, False, clWhite); Hit1.OnClick := @Chk1Click; Hit1.Cursor := crHand;
  Hit2 := Lbl(712, 308, 120, 24, 9, False, clWhite); Hit2.OnClick := @Chk2Click; Hit2.Cursor := crHand;

  LblStatus := Lbl(496, 262, 324, 24, 10, True, clWhite);
  BarBg := Img('bar_bg.bmp', 496, 300, 324, 12);
  BarFg := Img('bar_fg.bmp', 496, 300, 324, 12);
  LblPct := Lbl(496, 320, 324, 20, 9, False, $AE92A0);

  BtnMain := Img(Pic('btn_install'), 476, 452, 364, 56); BtnMain.OnClick := @MainClick; BtnMain.Cursor := crHand;
  SetStage(1);
  SetProgress(2, CustomMessage('Prep'));
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  WizardForm.NextButton.Top := -1000; WizardForm.BackButton.Top := -1000; WizardForm.CancelButton.Top := -1000;
  if CurPageID = wpSelectDir then begin SetStage(1); UpdateDir(); end
  else if (CurPageID = wpInstalling) or (CurPageID = wpPreparing) then SetStage(2)
  else if CurPageID = wpFinished then SetStage(3);
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  if MaxProgress > 0 then SetProgress(CurProgress * 80 div MaxProgress, CustomMessage('Copy'));
end;

{ Ярлык создаём и из кода — гарантированно, уже на рабочий pythonw. Перезаписывает тот же путь, что и [Icons], без дублей. }
procedure MakeLnk(LnkPath: String);
var Sh, Lnk: Variant;
begin
  try
    Sh := CreateOleObject('WScript.Shell');
    Lnk := Sh.CreateShortcut(LnkPath);
    Lnk.TargetPath := ExpandConstant('{app}\runtime\venv\Scripts\pythonw.exe');
    Lnk.Arguments := '"' + ExpandConstant('{app}\launcher.pyw') + '"';
    Lnk.WorkingDirectory := ExpandConstant('{app}');
    Lnk.IconLocation := ExpandConstant('{app}\office.ico');
    Lnk.Save;
  except
  end;
end;

procedure SetupRuntime();
var N, Code: Integer; Py: String;
begin
  DeleteFile(ExpandConstant('{app}\runtime\setup.log'));
  { 1) сам Python (uv ставит управляемый 3.11) }
  Py := RealPython();
  for N := 1 to 3 do
  begin
    if Py <> '' then Break;
    WizardForm.StatusLabel.Caption := FmtMessage(CustomMessage('PyTry'), [IntToStr(N)]);
    SetProgress(82 + N * 4, CustomMessage('Py'));
    RunLogged('python install 3.11 --no-bin', True);
    Py := RealPython();
  end;
  { 2) окружение. Сначала быстрый uv venv; если его трамплин не запускается (os error 2) —
       пересобираем штатным python -m venv: он кладёт настоящий python.exe без трамплина и работает везде. }
  if (Py <> '') and not VenvWorks() then
  begin
    SetProgress(92, CustomMessage('Env'));
    RunLogged('venv --seed --python "' + Py + '" "' + ExpandConstant('{app}\runtime\venv') + '"', True);
    if not VenvWorks() then
    begin
      DelTree(ExpandConstant('{app}\runtime\venv'), True, True, True);
      Exec(Py, '-m venv "' + ExpandConstant('{app}\runtime\venv') + '"', ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code);
    end;
  end;
  { подстраховка pyvenv.cfg — путь к настоящей папке Python (а не к папке-ссылке cpython-3.11-…) }
  if VenvWorks() and (Py <> '') then
    SaveStringToFile(ExpandConstant('{app}\runtime\venv\pyvenv.cfg'), 'home = ' + ExtractFileDir(Py) + #13#10 +
      'implementation = CPython' + #13#10 + 'version_info = 3.11' + #13#10 + 'include-system-site-packages = false' + #13#10, False);
  { 3) окно программы }
  if VenvWorks() and not DirExists(ExpandConstant('{app}\runtime\venv\Lib\site-packages\webview')) then
  begin
    SetProgress(95, CustomMessage('Win'));
    RunLogged('pip install --python "' + ExpandConstant('{app}\runtime\venv\Scripts\python.exe') + '" pywebview pystray pillow', True);
  end;
  { 4) ярлыки — гарантированно, уже на рабочий Python }
  if VenvWorks() then
  begin
    MakeLnk(ExpandConstant('{app}\{#AppName}.lnk'));       { ярлык запуска прямо в папке программы — всегда }
    if WantStart() then MakeLnk(ExpandConstant('{autoprograms}\{#AppName}.lnk'));
    if WantDesktop() then MakeLnk(ExpandConstant('{autodesktop}\{#AppName}.lnk'));
  end;
  if not VenvWorks() then
    MsgBox(FmtMessage(CustomMessage('PyFail'), [ExpandConstant('{app}\runtime\setup.log')]), mbError, MB_OK);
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

{ ffmpeg/Node нужны winget. Нет winget (старая Win 10) — честно говорим, что поставить руками. }
function NeedFfmpeg(): Boolean; begin Result := NotFound('ffmpeg') and HasWinget(); end;
function NeedNode(): Boolean; begin Result := NotFound('node') and HasWinget(); end;
function NeedGit(): Boolean; begin Result := NotFound('git') and HasWinget(); end;
function NeedWebView2(): Boolean; begin Result := WebView2Missing() and HasWinget(); end;

procedure CheckDeps();
var miss: String;
begin
  miss := '';
  if NotFound('ffmpeg') and not HasWinget() then miss := miss + CustomMessage('MissF') + #13#10;
  if NotFound('node') and not HasWinget() then miss := miss + CustomMessage('MissN') + #13#10;
  if NotFound('git') and not HasWinget() then miss := miss + CustomMessage('MissG') + #13#10;
  if miss <> '' then
    MsgBox(FmtMessage(CustomMessage('Miss'), [miss]), mbInformation, MB_OK);
end;

procedure HideClutter;
var rc: Integer;
begin
  { В папке программы человеку видны только ярлык, значок, settings.txt и ПРОЧТИ.txt — остальное прячем }
  Exec(ExpandConstant('{cmd}'),
    '/c attrib +h +s "{app}\*.py" "{app}\*.pyc" "{app}\*.pyd" "{app}\*.pyw" "{app}\*.pyi" "{app}\*.html" '
    + '"{app}\*.mjs" "{app}\*.bmp" "{app}\*.ico" "{app}\*.png" "{app}\*.json" "{app}\*.bat" '
    + '"{app}\license_public.txt" "{app}\license_server.txt" "{app}\revoked.json" 2>nul & '
    + 'attrib -h -s "{app}\settings.txt" "{app}\ПРОЧТИ.txt" "{app}\office.ico" 2>nul',
    '', SW_HIDE, ewWaitUntilTerminated, rc);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then begin SaveStringToFile(ExpandConstant('{app}\runtime\install_lang.txt'), ActiveLanguage(), False); SetupRuntime(); CheckDeps(); HideClutter(); SetProgress(100, CustomMessage('Done')); end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    if MsgBox(FmtMessage(CustomMessage('Wipe'), [ExpandConstant('{app}')]),
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(ExpandConstant('{app}'), True, True, True);
end;
