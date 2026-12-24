; Inno Setup script for the Wishlist Researcher Windows installer.
; Build from the repository root with:
;   set APP_VERSION=2.6.3
;   iscc installer\wishlist_researcher.iss

#define AppName "Wishlist Researcher"
#define AppPublisher "Wishlist Researcher"
#define AppExeName "WishlistResearcher.exe"
; Keep in sync with APP_USER_MODEL_ID in wishlist_app.py.
#define AppUserModelID "WishlistResearcher.Desktop"
#define AppVersion GetEnv("APP_VERSION")
#if AppVersion == ""
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6F2C8C3A-9B7E-4E2D-9C1A-3A5B7D9E1F20}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\WishlistResearcher
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=WishlistResearcher-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; App icon shown by Setup and used for the Add/Remove Programs entry.
SetupIconFile=..\assets\wishlist.ico
; Tells Explorer to refresh its icon cache at the end of Setup (and Uninstall) so
; an updated executable (and its shortcuts) replace the previously cached icon.
ChangesAssociations=yes
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
; The app creates this mutex so Setup can detect (and close) a running copy.
AppMutex=WishlistResearcherAppMutex
CloseApplications=yes
CloseApplicationsFilter=*.exe
RestartApplications=no
UninstallDisplayIcon={app}\{#AppExeName}
SetupLogging=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"; Flags: unchecked

[Files]
Source: "..\dist\WishlistResearcher\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"; AppUserModelID: "{#AppUserModelID}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

; Interactive installs get a "Launch" checkbox on the Finished page.
; Silent installs (the in-app updater) always relaunch so the app never
; disappears after an update.
[Run]
Filename: "{app}\{#AppExeName}"; Description: "Launch {#AppName}"; Flags: nowait postinstall; Check: not WizardSilent
Filename: "{app}\{#AppExeName}"; Flags: nowait; Check: WizardSilent

[UninstallRun]
Filename: "{cmd}"; Parameters: "/C taskkill /IM {#AppExeName} /F"; Flags: runhidden; RunOnceId: "KillApp"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN WishlistResearcher-PriceTracking /F"; Flags: runhidden; RunOnceId: "RemovePriceTracking"
