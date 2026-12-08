; Instalador de Windows de "Niveles Institucionales" (Inno Setup 6.3 o superior).
;
; Empaqueta la carpeta standalone que genera `python -m PyInstaller build.spec` en
; dist\NivelesInstitucionales\ (con NivelesInstitucionales.exe) y produce
; dist\installer\NivelesInstitucionales-Setup-<version>.exe.
;
; Uso (desde la raiz del repositorio):
;   iscc /DMyAppVersion=2.0.0 installer\NivelesInstitucionales.iss
; Parametros opcionales del preprocesador:
;   /DMyAppVersion=<x.y.z>  version (si falta, se lee de src\__version__.py)
;   /DDistDir=<ruta>        carpeta compilada a empaquetar (por defecto ..\dist\NivelesInstitucionales)
;   /DOutDir=<ruta>         carpeta de salida del instalador (por defecto ..\dist\installer)
;
; Instalacion por usuario y sin administrador (PrivilegesRequired=lowest) en
; %LOCALAPPDATA%\Programs\Niveles Institucionales. Los datos del usuario viven en
; %APPDATA%\NivelesInstitucionales (watchlist) y %LOCALAPPDATA%\NivelesInstitucionales
; (caches) y NO se borran al desinstalar salvo que el
; usuario marque la casilla "Eliminar tambien mis datos" (o, en modo silencioso,
; se pase /DELETEUSERDATA al desinstalador).
;
; WebView2: pywebview lo usa en Windows para la ventana nativa. El instalador
; comprueba si el Runtime esta presente y, si falta, avisa y ofrece abrir la
; pagina oficial de Microsoft. No descarga el bootstrapper automaticamente: eso
; exigiria red durante la instalacion, puede requerir elevacion y no hay un hash
; estable para verificar el binario descargado.

#ifndef MyAppName
  #define MyAppName "Niveles Institucionales"
#endif
#define MyAppExeName "NivelesInstitucionales.exe"
; Nombre de las carpetas de datos del usuario en %APPDATA% (watchlist) y %LOCALAPPDATA% (caches), las de
; src\reporting\userdata.py. Solo las pruebas lo cambian.
#ifndef MyAppDataDirName
  #define MyAppDataDirName "NivelesInstitucionales"
#endif
#define MyAppURL "https://github.com/intidie/niveles-compra-institucional"
; GUID fijo: NO cambiarlo nunca, permite que una version nueva reemplace a la anterior.
; (MyAppName, MyAppId y MyAppDataDirName solo se redefinen en pruebas aisladas.)
#ifndef MyAppId
  #define MyAppId "{5A9A13BC-4077-46F3-A474-A350A2AB87EC}"
#endif
#define WebView2ClientKey "Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

#ifndef DistDir
  #define DistDir AddBackslash(SourcePath) + "..\dist\NivelesInstitucionales"
#endif
#ifndef OutDir
  #define OutDir AddBackslash(SourcePath) + "..\dist\installer"
#endif

; Version: preferentemente /DMyAppVersion= desde el workflow; si no, se lee de src\__version__.py.
#ifndef MyAppVersion
  #define VersionFile AddBackslash(SourcePath) + "..\src\__version__.py"
  #if !FileExists(VersionFile)
    #error "Falta src\__version__.py; pasa /DMyAppVersion=x.y.z"
  #endif
  #define VersionLine ""
  #define VersionHandle FileOpen(VersionFile)
  #sub LeerLineaVersion
    #define LineaActual Trim(FileRead(VersionHandle))
    #if Pos("__version__", LineaActual) == 1
      #expr VersionLine = StringChange(LineaActual, "'", """")
    #endif
  #endsub
  #for {0; !FileEof(VersionHandle); 0} LeerLineaVersion
  #expr FileClose(VersionHandle)
  #if VersionLine == ""
    #error "No se encontro __version__ en src\__version__.py"
  #endif
  #define VersionResto Copy(VersionLine, Pos("""", VersionLine) + 1)
  #define MyAppVersion Copy(VersionResto, 1, Pos("""", VersionResto) - 1)
#endif

#if !FileExists(AddBackslash(DistDir) + MyAppExeName)
  #error "No existe " + AddBackslash(DistDir) + MyAppExeName + ": ejecuta antes python -m PyInstaller build.spec --noconfirm"
#endif

[Setup]
AppId={{#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppName}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases/latest
VersionInfoVersion={#MyAppVersion}
VersionInfoProductName={#MyAppName}
VersionInfoDescription=Instalador de {#MyAppName}
; Por usuario, sin UAC.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
; Muestra la pagina para elegir carpeta (y el grupo del menu Inicio se puede omitir).
DisableDirPage=no
DisableProgramGroupPage=yes
AllowNoIcons=yes
UsePreviousAppDir=yes
UsePreviousTasks=yes
UsePreviousLanguage=yes
ShowLanguageDialog=yes
; Solo 64 bits (el ejecutable de PyInstaller es x64).
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; Salida.
OutputDir={#OutDir}
OutputBaseFilename=NivelesInstitucionales-Setup-{#MyAppVersion}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; Cierra la app (Restart Manager) si esta abierta al actualizar; ademas [Code] lo comprueba.
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll,*.pyd
RestartApplications=no
; Desinstalador registrado en "Aplicaciones instaladas" (HKCU al ser por usuario).
Uninstallable=yes
CreateUninstallRegKey=yes
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
SetupLogging=yes
#if FileExists(AddBackslash(SourcePath) + "..\assets\icon.ico")
SetupIconFile={#AddBackslash(SourcePath)}..\assets\icon.ico
#endif

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
spanish.AppRunning={#MyAppName} está abierta. Ciérrala y pulsa Reintentar para continuar.
english.AppRunning={#MyAppName} is running. Close it and click Retry to continue.
spanish.WebView2Missing=No se encontró Microsoft Edge WebView2 Runtime, necesario para la ventana de la aplicación (viene con Windows 11 y con la mayoría de los Windows 10 actualizados).%n%nLa instalación continuará igualmente. ¿Quieres abrir ahora la página oficial de Microsoft para descargarlo?
english.WebView2Missing=Microsoft Edge WebView2 Runtime was not found. The application window needs it (it ships with Windows 11 and most up-to-date Windows 10).%n%nSetup will continue anyway. Do you want to open Microsoft's official download page now?
spanish.NonEmptyDir=La carpeta elegida no está vacía:%n%n%1%n%nAl desinstalar se eliminará esta carpeta con todo su contenido. ¿Seguro que quieres instalar aquí?
english.NonEmptyDir=The selected folder is not empty:%n%n%1%n%nUninstalling will delete this folder and everything in it. Install here anyway?
spanish.UninstallTitle=Desinstalar {#MyAppName}
english.UninstallTitle=Uninstall {#MyAppName}
spanish.UninstallDataInfo=Se eliminará el programa. Tus datos (watchlist personal y cachés) están en:%n%1%n%2%n%nSe conservan salvo que marques la casilla.
english.UninstallDataInfo=The program will be removed. Your data (personal watchlist and caches) is stored in:%n%1%n%2%n%nIt is kept unless you tick the box.
spanish.UninstallDeleteData=Eliminar también mis datos
english.UninstallDeleteData=Also delete my data
spanish.UninstallContinue=Desinstalar
english.UninstallContinue=Uninstall

[Tasks]
; Marcada por defecto (sin el flag "unchecked"). En silencioso se desactiva con /MERGETASKS="!desktopicon".
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Restos generados en tiempo de ejecucion dentro de la carpeta del programa (no los datos de usuario,
; que viven en %APPDATA% y %LOCALAPPDATA%\NivelesInstitucionales). La pagina de carpeta avisa si se elige una carpeta no vacia.
Type: filesandordirs; Name: "{app}"

[Code]
var
  DeleteUserData: Boolean;

function IsAppRunning(): Boolean;
var
  Locator, Service, Procs: Variant;
begin
  Result := False;
  try
    Locator := CreateOleObject('WbemScripting.SWbemLocator');
    Service := Locator.ConnectServer('.', 'root\CIMV2');
    Procs := Service.ExecQuery('SELECT ProcessId FROM Win32_Process WHERE Name = ''{#MyAppExeName}''');
    Result := Procs.Count > 0;
  except
    Log('No se pudo consultar WMI: ' + GetExceptionMessage());
    Result := False;
  end;
end;

function WaitAppClosed(): Boolean;
begin
  Result := True;
  while IsAppRunning() do
  begin
    if MsgBox(CustomMessage('AppRunning'), mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

function ValidVersion(const V: String): Boolean;
begin
  Result := (V <> '') and (V <> '0.0.0.0');
end;

function WebView2Installed(): Boolean;
var
  V: String;
begin
  Result :=
    (RegQueryStringValue(HKLM32, 'SOFTWARE\{#WebView2ClientKey}', 'pv', V) and ValidVersion(V)) or
    (IsWin64 and RegQueryStringValue(HKLM64, 'SOFTWARE\{#WebView2ClientKey}', 'pv', V) and ValidVersion(V)) or
    (RegQueryStringValue(HKCU, 'Software\{#WebView2ClientKey}', 'pv', V) and ValidVersion(V));
end;

function InitializeSetup(): Boolean;
var
  ErrorCode: Integer;
begin
  Result := True;
  if IsAppRunning() then
  begin
    if WizardSilent() then
      Log('La aplicacion esta abierta; CloseApplications intentara cerrarla.')
    else if not WaitAppClosed() then
    begin
      Result := False;
      Exit;
    end;
  end;

  if not WebView2Installed() then
  begin
    Log('WebView2 Runtime no encontrado.');
    if not WizardSilent() then
      if MsgBox(CustomMessage('WebView2Missing'), mbInformation, MB_YESNO) = IDYES then
        ShellExec('open', 'https://developer.microsoft.com/microsoft-edge/webview2/', '', '',
          SW_SHOWNORMAL, ewNoWait, ErrorCode);
  end;
end;

function DirHasOtherContent(const Dir: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := False;
  if not DirExists(Dir) then
    Exit;
  if FileExists(AddBackslash(Dir) + '{#MyAppExeName}') then
    Exit;  { instalacion previa: se actualiza encima }
  if FindFirst(AddBackslash(Dir) + '*', FindRec) then
  begin
    try
      repeat
        if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        begin
          Result := True;
          Exit;
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and (not WizardSilent()) and DirHasOtherContent(WizardDirValue()) then
    Result := MsgBox(FmtMessage(CustomMessage('NonEmptyDir'), [WizardDirValue()]),
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
end;

function HasCmdLineParam(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

function UserDataDir(): String;
begin
  Result := ExpandConstant('{userappdata}\{#MyAppDataDirName}');
end;

function UserCacheDir(): String;
begin
  Result := ExpandConstant('{localappdata}\{#MyAppDataDirName}');
end;

{ Dialogo de desinstalacion con la casilla "Eliminar tambien mis datos" (desmarcada). }
function AskDeleteUserData(var Cancelled: Boolean): Boolean;
var
  Form: TSetupForm;
  Info: TNewStaticText;
  Check: TNewCheckBox;
  OkButton, CancelButton: TNewButton;
begin
  Result := False;
  Cancelled := False;
  Form := CreateCustomForm(ScaleX(460), ScaleY(186), False, False);
  try
    Form.Caption := CustomMessage('UninstallTitle');

    Info := TNewStaticText.Create(Form);
    Info.Parent := Form;
    Info.Left := ScaleX(16);
    Info.Top := ScaleY(16);
    Info.Width := Form.ClientWidth - ScaleX(32);
    Info.AutoSize := False;
    Info.WordWrap := True;
    Info.Height := ScaleY(88);
    Info.Caption := FmtMessage(CustomMessage('UninstallDataInfo'), [UserDataDir(), UserCacheDir()]);

    Check := TNewCheckBox.Create(Form);
    Check.Parent := Form;
    Check.Left := ScaleX(16);
    Check.Top := Info.Top + Info.Height + ScaleY(8);
    Check.Width := Form.ClientWidth - ScaleX(32);
    Check.Height := ScaleY(20);
    Check.Caption := CustomMessage('UninstallDeleteData');
    Check.Checked := False;

    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Width := ScaleX(90);
    CancelButton.Height := ScaleY(25);
    CancelButton.Left := Form.ClientWidth - CancelButton.Width - ScaleX(16);
    CancelButton.Top := Form.ClientHeight - CancelButton.Height - ScaleY(12);
    CancelButton.Caption := SetupMessage(msgButtonCancel);
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;

    OkButton := TNewButton.Create(Form);
    OkButton.Parent := Form;
    OkButton.Width := ScaleX(90);
    OkButton.Height := ScaleY(25);
    OkButton.Left := CancelButton.Left - OkButton.Width - ScaleX(8);
    OkButton.Top := CancelButton.Top;
    OkButton.Caption := CustomMessage('UninstallContinue');
    OkButton.ModalResult := mrOk;
    OkButton.Default := True;

    Form.ActiveControl := OkButton;
    if Form.ShowModal() = mrOk then
      Result := Check.Checked
    else
      Cancelled := True;
  finally
    Form.Free();
  end;
end;

function InitializeUninstall(): Boolean;
var
  Cancelled: Boolean;
begin
  Result := True;
  DeleteUserData := False;
  if UninstallSilent() then
  begin
    DeleteUserData := HasCmdLineParam('/DELETEUSERDATA');
    Exit;
  end;
  if not WaitAppClosed() then
  begin
    Result := False;
    Exit;
  end;
  DeleteUserData := AskDeleteUserData(Cancelled);
  if Cancelled then
    Result := False;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and DeleteUserData then
  begin
    if DirExists(UserDataDir()) then
    begin
      Log('Eliminando datos de usuario: ' + UserDataDir());
      DelTree(UserDataDir(), True, True, True);
    end;
    if DirExists(UserCacheDir()) then
    begin
      Log('Eliminando caches: ' + UserCacheDir());
      DelTree(UserCacheDir(), True, True, True);
    end;
  end;
end;
