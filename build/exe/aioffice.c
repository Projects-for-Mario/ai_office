/* AI-Office.exe: окно офиса под своим именем и знаком (в диспетчере задач и в Discord виден «AI-Office», а не Python).

   Своего кода офиса здесь нет. Программа находит Python в runtime\venv, загружает его в себя и запускает launcher.pyw, как это делает
   pythonw.exe. Не вышло по любой причине: запускает launcher.pyw обычным pythonw.exe, поэтому хуже, чем раньше, не станет.
   Собирается в GitHub Actions (build.yml), в репозитории только исходник. */
#ifndef UNICODE
#define UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>
#include <stdlib.h>

#define N 2048
typedef void (__cdecl *SetName)(const wchar_t *);
typedef int (__cdecl *PyMain)(int, wchar_t **);
static wchar_t base[N], venv[N], home[N], tmp[N];

static BOOL exists(const wchar_t *p) { return GetFileAttributesW(p) != INVALID_FILE_ATTRIBUTES; }

static BOOL start(const wchar_t *exe, const wchar_t *tail) {        /* exe + хвост командной строки */
    static wchar_t cmd[16384];
    STARTUPINFOW si; PROCESS_INFORMATION pi;
    if (wcslen(exe) + wcslen(tail) + 8 > 16384) return FALSE;
    swprintf(cmd, 16384, L"\"%ls\" %ls", exe, tail);
    ZeroMemory(&si, sizeof si); si.cb = sizeof si;
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, 0, NULL, base, &si, &pi)) return FALSE;
    AllowSetForegroundWindow(pi.dwProcessId);
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    return TRUE;
}

static BOOL read_home(void) {                                       /* строка «home = …» из pyvenv.cfg: где лежит сам Python */
    static char b[8192]; DWORD n = 0; char *p; int i = 0;
    HANDLE f;
    swprintf(tmp, N, L"%ls\\pyvenv.cfg", venv);
    f = CreateFileW(tmp, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return FALSE;
    ReadFile(f, b, sizeof b - 1, &n, NULL); CloseHandle(f); b[n] = 0;
    for (p = b; p; p = strchr(p, '\n') ? strchr(p, '\n') + 1 : NULL) {
        while (*p == ' ' || *p == '\t' || (unsigned char)*p == 0xEF || (unsigned char)*p == 0xBB || (unsigned char)*p == 0xBF) p++;
        if (_strnicmp(p, "home", 4)) continue;
        p += 4; while (*p == ' ' || *p == '\t') p++;
        if (*p++ != '=') continue;
        while (*p == ' ' || *p == '\t') p++;
        while (p[i] && p[i] != '\r' && p[i] != '\n') i++;
        while (i && p[i - 1] == ' ') i--;
        n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, p, i, home, N - 1);
        if (!n) n = MultiByteToWideChar(CP_ACP, 0, p, i, home, N - 1);      /* установщик пишет путь в кодировке Windows */
        home[n] = 0;
        return n > 0 && exists(home);
    }
    return FALSE;
}

static HMODULE load_python(void) {                                  /* python311.dll и то, что модули ищут рядом с ней */
    static const wchar_t *more[] = { L"vcruntime140.dll", L"vcruntime140_1.dll", L"python3.dll" };
    WIN32_FIND_DATAW d; HANDLE h; HMODULE m = NULL; int i;
    swprintf(tmp, N, L"%ls\\python3*.dll", home);
    h = FindFirstFileW(tmp, &d);
    if (h == INVALID_HANDLE_VALUE) return NULL;
    do {
        if (wcslen(d.cFileName) >= 12 && wcslen(d.cFileName) <= 13 && !wcsstr(d.cFileName, L"_d")) {      /* не python3.dll */
            swprintf(tmp, N, L"%ls\\%ls", home, d.cFileName);
            m = LoadLibraryExW(tmp, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
        }
    } while (!m && FindNextFileW(h, &d));
    FindClose(h);
    for (i = 0; m && i < 3; i++) {
        swprintf(tmp, N, L"%ls\\%ls", home, more[i]);
        if (exists(tmp)) LoadLibraryExW(tmp, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    }
    return m;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR line, int show) {
    static wchar_t self[N], pyw[N], tail[8192];
    HMODULE m; SetName name = NULL; PyMain run = NULL; wchar_t *p;
    (void)inst; (void)prev; (void)show;
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
    GetModuleFileNameW(NULL, self, N); wcscpy(base, self);
    if ((p = wcsrchr(base, L'\\'))) *p = 0;
    if (wcslen(base) > 900) return 1;
    SetCurrentDirectoryW(base);
    swprintf(venv, N, L"%ls\\runtime\\venv", base);
    swprintf(pyw, N, L"%ls\\Scripts\\pythonw.exe", venv);
    if (!line || !*line) {                                          /* двойной щелчок по файлу: офис ищет свои окна по launcher.pyw в командной строке */
        swprintf(tail, 8192, L"\"%ls\\launcher.pyw\"", base);
        if (start(self, tail)) return 0;
        line = tail;
    }
    if (exists(pyw) && read_home() && (m = load_python())) {
        name = (SetName)(void *)GetProcAddress(m, "Py_SetProgramName");
        run = (PyMain)(void *)GetProcAddress(m, "Py_Main");
    }
    if (name && run) {
        name(pyw);                                                  /* Python считает, что его запустили из runtime\venv: те же модули */
        return run(__argc, __wargv);
    }
    if (exists(pyw) && start(pyw, line)) return 0;
    MessageBoxW(NULL, L"Не нашлась часть программы. Запусти установщик офиса ещё раз: цеха, ролики и настройки останутся.", L"AI-Office", MB_ICONWARNING | MB_SETFOREGROUND);
    return 1;
}
