/*
 * AllHarness Windows native launcher.
 *
 * Zero-dependency Win32 C launcher for the embeddable Python runtime.  The
 * same source builds both the console executable (ALLHARNESS_GUI=0) and the
 * windowless tray launcher (ALLHARNESS_GUI=1).
 */
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif

#include <windows.h>

#include <stdarg.h>
#include <stdio.h>
#include <wchar.h>

#ifndef ALLHARNESS_GUI
#define ALLHARNESS_GUI 0
#endif

#define ALLHARNESS_CMDLINE_CHARS 32768
#define ALLHARNESS_PATH_CHARS 32768

static void format_message_args(wchar_t *out, size_t out_chars, const wchar_t *fmt, va_list args)
{
#ifdef _MSC_VER
    _vsnwprintf_s(out, out_chars, _TRUNCATE, fmt, args);
#else
    vsnwprintf(out, out_chars, fmt, args);
#endif
    if (out_chars > 0) {
        out[out_chars - 1] = L'\0';
    }
}

static size_t bounded_len(const wchar_t *text, size_t limit)
{
    size_t n = 0;
    while (n < limit && text[n] != L'\0') {
        ++n;
    }
    return n;
}

static void trim_error_text(wchar_t *text)
{
    size_t n = bounded_len(text, 2048);
    while (n > 0 && (text[n - 1] == L'\r' || text[n - 1] == L'\n' || text[n - 1] == L' ')) {
        text[--n] = L'\0';
    }
}

static void format_win32_error(DWORD error, wchar_t *out, size_t out_chars)
{
    DWORD written;
    if (out_chars == 0) {
        return;
    }
    out[0] = L'\0';
    written = FormatMessageW(
        FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
        NULL,
        error,
        MAKELANGID(LANG_NEUTRAL, SUBLANG_DEFAULT),
        out,
        (DWORD)out_chars,
        NULL);
    if (written == 0) {
        swprintf(out, out_chars, L"Win32 error %lu", (unsigned long)error);
    }
    trim_error_text(out);
}

static void report_error(const wchar_t *title, const wchar_t *fmt, ...)
{
    wchar_t formatted[2048];
    va_list args;

    va_start(args, fmt);
    format_message_args(formatted, 2048, fmt, args);
    va_end(args);
    formatted[2047] = L'\0';

#if ALLHARNESS_GUI
    MessageBoxW(NULL, formatted, title, MB_OK | MB_ICONERROR | MB_SETFOREGROUND);
#else
    fwprintf(stderr, L"%s: %s\n", title, formatted);
#endif
}

static void report_win32_error(const wchar_t *title, const wchar_t *action, DWORD error)
{
    wchar_t detail[1024];
    format_win32_error(error, detail, 1024);
    report_error(title, L"%s failed: %s (0x%08lx)", action, detail, (unsigned long)error);
}

/*
 * Return the unparsed remainder of this process command line after argv[0].
 * Keeping the tail verbatim preserves quoting, spaces, and shell metacharacters
 * exactly as the caller supplied them; the child Python process receives the
 * same command-line tail rather than a lossy argv re-encoding.
 */
static const wchar_t *command_line_tail(const wchar_t *cmdline)
{
    const wchar_t *p = cmdline;
    int quoted = 0;

    while (*p == L' ' || *p == L'\t') {
        ++p;
    }
    while (*p != L'\0') {
        if (*p == L'\\') {
            size_t slashes = 0;
            while (p[slashes] == L'\\') {
                ++slashes;
            }
            if (p[slashes] == L'"') {
                if ((slashes % 2U) == 0U) {
                    if (quoted && p[slashes + 1] == L'"') {
                        p += slashes + 2;
                        continue;
                    }
                    quoted = !quoted;
                }
                p += slashes + 1;
                continue;
            }
            p += slashes;
            continue;
        }
        if (*p == L'"') {
            if (quoted && p[1] == L'"') {
                p += 2;
                continue;
            }
            quoted = !quoted;
            ++p;
            continue;
        }
        if (!quoted && (*p == L' ' || *p == L'\t')) {
            break;
        }
        ++p;
    }
    return p;
}

static BOOL get_executable_dir(wchar_t *out, size_t out_chars)
{
    DWORD len;
    wchar_t *slash;
    size_t n;

    if (out_chars < 8) {
        return FALSE;
    }
    len = GetModuleFileNameW(NULL, out, (DWORD)out_chars);
    if (len == 0 || len >= out_chars) {
        return FALSE;
    }
    slash = wcsrchr(out, L'\\');
    if (slash == NULL) {
        return FALSE;
    }
    *slash = L'\0';
    n = bounded_len(out, out_chars);
    /* Keep a drive root usable as a directory; trim other trailing separators. */
    while (n > 3 && out[n - 1] == L'\\') {
        out[--n] = L'\0';
    }
    return n > 0;
}

static BOOL join_path(wchar_t *out, size_t out_chars, const wchar_t *dir, const wchar_t *leaf)
{
    size_t n = bounded_len(dir, ALLHARNESS_PATH_CHARS);
    int written;
    if (n > 0 && dir[n - 1] == L'\\') {
        written = swprintf(out, out_chars, L"%s%s", dir, leaf);
    } else {
        written = swprintf(out, out_chars, L"%s\\%s", dir, leaf);
    }
    return written >= 0 && (size_t)written < out_chars;
}

static BOOL build_child_command_line(
    wchar_t *out,
    size_t out_chars,
    const wchar_t *python_exe,
    const wchar_t *tail)
{
#if ALLHARNESS_GUI
    const wchar_t *mode_args = L" -I -m agent_board.cli tray";
#else
    const wchar_t *mode_args = L" -I -m agent_board.cli";
#endif
    int written = swprintf(out, out_chars, L"\"%s\"%s%s", python_exe, mode_args, tail);
    return written >= 0 && (size_t)written < out_chars;
}

#if !ALLHARNESS_GUI
static BOOL std_handles_are_usable(STARTUPINFOW *si)
{
    si->hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    si->hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    si->hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (si->hStdInput == NULL || si->hStdInput == INVALID_HANDLE_VALUE ||
        si->hStdOutput == NULL || si->hStdOutput == INVALID_HANDLE_VALUE ||
        si->hStdError == NULL || si->hStdError == INVALID_HANDLE_VALUE) {
        return FALSE;
    }
    si->dwFlags |= STARTF_USESTDHANDLES;
    return TRUE;
}

static BOOL WINAPI ignore_ctrl_c_handler(DWORD ctrl_type)
{
    if (ctrl_type == CTRL_C_EVENT) {
        /* Python receives the same console event; the launcher must stay alive
         * long enough to propagate the child's real exit code. */
        return TRUE;
    }
    return FALSE;
}

static BOOL create_kill_on_close_job(HANDLE *job_out)
{
    HANDLE job;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;

    *job_out = NULL;
    job = CreateJobObjectW(NULL, NULL);
    if (job == NULL) {
        return FALSE;
    }
    ZeroMemory(&limits, sizeof(limits));
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        CloseHandle(job);
        return FALSE;
    }
    *job_out = job;
    return TRUE;
}

static int run_console_child(const wchar_t *exe_dir, const wchar_t *python_exe, const wchar_t *tail)
{
    wchar_t cmdline[ALLHARNESS_CMDLINE_CHARS];
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    HANDLE job = NULL;
    HANDLE thread = NULL;
    HANDLE process = NULL;
    BOOL inherit_handles;
    BOOL assigned = FALSE;
    DWORD exit_code = 1;
    DWORD wait_result;
    int result = 1;

    if (!build_child_command_line(cmdline, ALLHARNESS_CMDLINE_CHARS, python_exe, tail)) {
        report_error(L"AllHarness", L"command line is too long");
        return 1;
    }

    if (!create_kill_on_close_job(&job)) {
        report_win32_error(L"AllHarness", L"CreateJobObject/SetInformationJobObject", GetLastError());
        return 1;
    }

    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    inherit_handles = std_handles_are_usable(&si);
    ZeroMemory(&pi, sizeof(pi));

    /* CTRL+C ignorance is an inheritable console attribute on Windows.  Some
     * automation shells start their children with that attribute set; clear it
     * before CreateProcess or embedded Python would never see Ctrl+C at all.
     * The launcher itself still uses a real handler so it can wait for Python
     * and propagate the exact child exit code. */
    SetConsoleCtrlHandler(NULL, FALSE);
    SetConsoleCtrlHandler(ignore_ctrl_c_handler, TRUE);

    if (!CreateProcessW(
            NULL,
            cmdline,
            NULL,
            NULL,
            inherit_handles,
            CREATE_SUSPENDED,
            NULL,
            exe_dir,
            &si,
            &pi)) {
        report_win32_error(L"AllHarness", L"CreateProcess", GetLastError());
        goto cleanup;
    }
    process = pi.hProcess;
    thread = pi.hThread;

    if (!AssignProcessToJobObject(job, process)) {
        report_win32_error(L"AllHarness", L"AssignProcessToJobObject", GetLastError());
        TerminateProcess(process, 1);
        WaitForSingleObject(process, 5000);
        goto cleanup;
    }
    assigned = TRUE;

    if (ResumeThread(thread) == (DWORD)-1) {
        report_win32_error(L"AllHarness", L"ResumeThread", GetLastError());
        TerminateProcess(process, 1);
        WaitForSingleObject(process, 5000);
        goto cleanup;
    }
    CloseHandle(thread);
    thread = NULL;

    wait_result = WaitForSingleObject(process, INFINITE);
    if (wait_result != WAIT_OBJECT_0) {
        report_win32_error(L"AllHarness", L"WaitForSingleObject", GetLastError());
        TerminateProcess(process, 1);
        WaitForSingleObject(process, 5000);
        goto cleanup;
    }
    if (!GetExitCodeProcess(process, &exit_code)) {
        report_win32_error(L"AllHarness", L"GetExitCodeProcess", GetLastError());
        goto cleanup;
    }
    result = (int)exit_code;

cleanup:
    if (thread != NULL) {
        CloseHandle(thread);
    }
    if (process != NULL) {
        CloseHandle(process);
    }
    if (job != NULL) {
        /* The child has exited on the normal path.  If the launcher is killed
         * externally before this point, closing the job object kills the whole
         * child tree instead of leaving an orphaned embedded python.exe. */
        CloseHandle(job);
    }
    (void)assigned;
    return result;
}
#endif

#if ALLHARNESS_GUI
static int run_gui_child(const wchar_t *exe_dir, const wchar_t *pythonw_exe, const wchar_t *tail)
{
    wchar_t cmdline[ALLHARNESS_CMDLINE_CHARS];
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    DWORD wait_result;
    DWORD exit_code = 0;

    if (!build_child_command_line(cmdline, ALLHARNESS_CMDLINE_CHARS, pythonw_exe, tail)) {
        report_error(L"AllHarness", L"command line is too long");
        return 1;
    }

    ZeroMemory(&si, sizeof(si));
    si.cb = sizeof(si);
    ZeroMemory(&pi, sizeof(pi));

    if (!CreateProcessW(
            NULL,
            cmdline,
            NULL,
            NULL,
            FALSE,
            CREATE_NO_WINDOW,
            NULL,
            exe_dir,
            &si,
            &pi)) {
        wchar_t action[ALLHARNESS_PATH_CHARS + 64];
        swprintf(action, ALLHARNESS_PATH_CHARS + 64, L"CreateProcess (%s)", pythonw_exe);
        report_win32_error(L"AllHarness", action, GetLastError());
        return 1;
    }

    /* A missing tray module or interpreter bootstrap error normally makes the
     * pythonw process exit immediately.  Surface that instead of failing
     * silently; a healthy tray keeps running and this probe times out. */
    wait_result = WaitForSingleObject(pi.hProcess, 1200);
    if (wait_result == WAIT_OBJECT_0 && GetExitCodeProcess(pi.hProcess, &exit_code) && exit_code != 0) {
        report_error(
            L"AllHarness",
            L"The tray process exited immediately with code %lu.\n\nIf app\\agent_board\\win_tray.py is present, the gateway startup failed before the tray could open. Inspect tray.log in the AllHarness state directory for the exact cause (for example a credential or port conflict).",
            (unsigned long)exit_code);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        return (int)exit_code;
    }

    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
#endif

static void remove_legacy_credential_aliases(void)
{
    static const wchar_t *const names[] = {
        L"FLOWOPS_MAINT_KEY",
        L"FLOWOPS_BOARD_VIEW_KEY",
    };
    size_t index;

    for (index = 0; index < sizeof(names) / sizeof(names[0]); index++) {
        SetEnvironmentVariableW(names[index], NULL);
    }
}

static int allharness_launch(void)
{
    wchar_t exe_dir[ALLHARNESS_PATH_CHARS];
    wchar_t python_exe[ALLHARNESS_PATH_CHARS];
    const wchar_t *tail;

    if (!get_executable_dir(exe_dir, ALLHARNESS_PATH_CHARS)) {
        report_error(L"AllHarness", L"Unable to resolve the launcher directory");
        return 1;
    }
    if (!SetEnvironmentVariableW(L"ALLHARNESS_INSTALL_DIR", exe_dir)) {
        report_win32_error(L"AllHarness", L"SetEnvironmentVariable(ALLHARNESS_INSTALL_DIR)", GetLastError());
        return 1;
    }
    remove_legacy_credential_aliases();

#if ALLHARNESS_GUI
    if (!join_path(python_exe, ALLHARNESS_PATH_CHARS, exe_dir, L"runtime\\pythonw.exe")) {
#else
    if (!join_path(python_exe, ALLHARNESS_PATH_CHARS, exe_dir, L"runtime\\python.exe")) {
#endif
        report_error(L"AllHarness", L"Runtime path is too long");
        return 1;
    }
    if (GetFileAttributesW(python_exe) == INVALID_FILE_ATTRIBUTES) {
        report_error(
            L"AllHarness",
            L"Embedded Python runtime not found:\n%s\n\nReinstall AllHarness or restore the runtime directory.",
            python_exe);
        return 2;
    }

    tail = command_line_tail(GetCommandLineW());
#if ALLHARNESS_GUI
    return run_gui_child(exe_dir, python_exe, tail);
#else
    return run_console_child(exe_dir, python_exe, tail);
#endif
}

#if ALLHARNESS_GUI
int WINAPI WinMain(HINSTANCE instance, HINSTANCE previous, LPSTR command_line, int show_command)
{
    (void)instance;
    (void)previous;
    (void)command_line;
    (void)show_command;
    return allharness_launch();
}
#else
int main(void)
{
    return allharness_launch();
}
#endif
