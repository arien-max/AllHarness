#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <ole2.h>
#include <shellapi.h>

#include <algorithm>
#include <cctype>
#include <cwctype>
#include <cstdint>
#include <string>
#include <vector>

#include "WebView2.h"

namespace {

constexpr wchar_t kWindowClassName[] = L"AllHarnessClientWindow";
constexpr wchar_t kWindowTitle[] = L"AllHarness";
constexpr wchar_t kSingleInstanceMutex[] = L"Local\\AllHarnessClientWindow";
constexpr UINT WM_APP_GATEWAY_READY = WM_APP + 41;
constexpr UINT WM_APP_WEBVIEW_FAILED = WM_APP + 42;

using CreateEnvironmentWithOptionsFn = HRESULT(STDAPICALLTYPE*)(
    PCWSTR browserExecutableFolder,
    PCWSTR userDataFolder,
    ICoreWebView2EnvironmentOptions* environmentOptions,
    ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler* environmentCreatedHandler);

struct AppState {
    HWND hwnd = nullptr;
    HINSTANCE instance = nullptr;
    std::wstring exe_dir;
    std::wstring workspace;
    std::wstring state_dir_arg;
    std::wstring forwarded_args;
    std::wstring gateway_url;
    std::wstring startup_error;
    bool gateway_ready = false;
    bool webview_ready = false;
    bool webview_unavailable = false;
    bool fallback_opened = false;
    HMODULE webview_loader = nullptr;
    ICoreWebView2Environment* environment = nullptr;
    ICoreWebView2Controller* controller = nullptr;
    ICoreWebView2* webview = nullptr;
    CRITICAL_SECTION lock;
};

const wchar_t kLoadingHtml[] = LR"HTML(<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AllHarness</title>
<style>
html,body{margin:0;width:100%;height:100%;overflow:hidden;background:#0c1017;color:#e5e7eb;font-family:"Segoe UI",Arial,sans-serif}
body{display:flex;align-items:center;justify-content:center}
.shell{text-align:center;transform:translateY(-4vh)}
.mark{width:54px;height:54px;margin:0 auto 22px;border-radius:16px;background:linear-gradient(135deg,#667eea,#8b5cf6);box-shadow:0 18px 55px rgba(102,126,234,.28);position:relative}
.mark:after{content:"";position:absolute;inset:15px;border:2px solid rgba(255,255,255,.9);border-radius:9px;border-right-color:transparent;transform:rotate(45deg)}
h1{font-size:24px;line-height:1;margin:0 0 10px;font-weight:600;letter-spacing:.01em}
p{margin:0;color:#9ca3af;font-size:13px;letter-spacing:.02em}
.bar{width:148px;height:2px;margin:28px auto 0;border-radius:99px;background:rgba(255,255,255,.09);overflow:hidden}
.bar:before{content:"";display:block;width:54px;height:100%;border-radius:inherit;background:#8b9cf9;animation:slide 1.15s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-56px)}100%{transform:translateX(154px)}}
</style>
</head>
<body><div class="shell"><div class="mark"></div><h1>AllHarness</h1><p>Starting local control plane…</p><div class="bar"></div></div></body>
</html>)HTML";

std::wstring get_env(const wchar_t* name) {
    DWORD size = GetEnvironmentVariableW(name, nullptr, 0);
    if (size == 0) {
        return L"";
    }
    std::wstring value(size, L'\0');
    DWORD written = GetEnvironmentVariableW(name, value.data(), size);
    if (written == 0 || written >= size) {
        return L"";
    }
    value.resize(written);
    return value;
}

std::string wide_to_utf8(const std::wstring& input) {
    if (input.empty()) {
        return "";
    }
    int bytes = WideCharToMultiByte(CP_UTF8, 0, input.data(), static_cast<int>(input.size()), nullptr, 0, nullptr, nullptr);
    if (bytes <= 0) {
        return "";
    }
    std::string output(static_cast<size_t>(bytes), '\0');
    WideCharToMultiByte(CP_UTF8, 0, input.data(), static_cast<int>(input.size()), output.data(), bytes, nullptr, nullptr);
    return output;
}

std::wstring utf8_to_wide(const std::string& input) {
    if (input.empty()) {
        return L"";
    }
    int chars = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, input.data(), static_cast<int>(input.size()), nullptr, 0);
    if (chars <= 0) {
        chars = MultiByteToWideChar(CP_UTF8, 0, input.data(), static_cast<int>(input.size()), nullptr, 0);
    }
    if (chars <= 0) {
        return L"";
    }
    std::wstring output(static_cast<size_t>(chars), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, input.data(), static_cast<int>(input.size()), output.data(), chars);
    return output;
}

std::wstring local_app_data_dir() {
    std::wstring base = get_env(L"LOCALAPPDATA");
    if (base.empty()) {
        base = get_env(L"TEMP");
    }
    if (base.empty()) {
        base = L".";
    }
    return base + L"\\AllHarness";
}

void append_log(const std::wstring& line) {
    std::wstring dir = local_app_data_dir();
    CreateDirectoryW(dir.c_str(), nullptr);
    std::wstring path = dir + L"\\client.log";
    HANDLE file = CreateFileW(path.c_str(), FILE_APPEND_DATA, FILE_SHARE_READ, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        return;
    }
    std::string bytes = wide_to_utf8(line + L"\r\n");
    DWORD written = 0;
    WriteFile(file, bytes.data(), static_cast<DWORD>(bytes.size()), &written, nullptr);
    CloseHandle(file);
}

std::wstring module_dir(HINSTANCE instance) {
    std::wstring buffer(MAX_PATH, L'\0');
    for (;;) {
        DWORD written = GetModuleFileNameW(instance, buffer.data(), static_cast<DWORD>(buffer.size()));
        if (written == 0) {
            return L".";
        }
        if (written < buffer.size() - 1) {
            buffer.resize(written);
            break;
        }
        buffer.resize(buffer.size() * 2);
    }
    size_t slash = buffer.find_last_of(L"\\/");
    if (slash == std::wstring::npos) {
        return L".";
    }
    return buffer.substr(0, slash);
}

std::wstring quote_arg(const std::wstring& value) {
    std::wstring out = L"\"";
    size_t slashes = 0;
    for (wchar_t ch : value) {
        if (ch == L'\\') {
            ++slashes;
            continue;
        }
        if (ch == L'"') {
            out.append(slashes * 2 + 1, L'\\');
            out.push_back(L'"');
        } else {
            out.append(slashes, L'\\');
            out.push_back(ch);
        }
        slashes = 0;
    }
    out.append(slashes * 2, L'\\');
    out.push_back(L'"');
    return out;
}

bool start_process(const std::wstring& exe, const std::wstring& arguments, const std::wstring& working_dir) {
    std::wstring command = quote_arg(exe);
    if (!arguments.empty()) {
        command += L" " + arguments;
    }
    std::vector<wchar_t> mutable_command(command.begin(), command.end());
    mutable_command.push_back(L'\0');
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    BOOL ok = CreateProcessW(
        exe.c_str(),
        mutable_command.data(),
        nullptr,
        nullptr,
        FALSE,
        CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
        nullptr,
        working_dir.empty() ? nullptr : working_dir.c_str(),
        &si,
        &pi);
    if (!ok) {
        return false;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return true;
}

bool read_small_file(const std::wstring& path, std::string* bytes) {
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        return false;
    }
    LARGE_INTEGER size{};
    if (!GetFileSizeEx(file, &size) || size.QuadPart < 0 || size.QuadPart > 65536) {
        CloseHandle(file);
        return false;
    }
    bytes->assign(static_cast<size_t>(size.QuadPart), '\0');
    DWORD read = 0;
    BOOL ok = bytes->empty() || ReadFile(file, bytes->data(), static_cast<DWORD>(bytes->size()), &read, nullptr);
    CloseHandle(file);
    if (!ok || read != bytes->size()) {
        return false;
    }
    return true;
}

int hex_digit(wchar_t ch) {
    if (ch >= L'0' && ch <= L'9') return ch - L'0';
    if (ch >= L'a' && ch <= L'f') return ch - L'a' + 10;
    if (ch >= L'A' && ch <= L'F') return ch - L'A' + 10;
    return -1;
}

std::wstring json_string_value(const std::wstring& text, const wchar_t* key) {
    std::wstring needle = L"\"";
    needle += key;
    needle += L"\"";
    size_t pos = text.find(needle);
    if (pos == std::wstring::npos) {
        return L"";
    }
    pos = text.find(L':', pos + needle.size());
    if (pos == std::wstring::npos) {
        return L"";
    }
    ++pos;
    while (pos < text.size() && iswspace(text[pos])) {
        ++pos;
    }
    if (pos >= text.size() || text[pos] != L'"') {
        return L"";
    }
    ++pos;
    std::wstring out;
    while (pos < text.size()) {
        wchar_t ch = text[pos++];
        if (ch == L'"') {
            return out;
        }
        if (ch != L'\\' || pos >= text.size()) {
            out.push_back(ch);
            continue;
        }
        wchar_t esc = text[pos++];
        switch (esc) {
        case L'"': out.push_back(L'"'); break;
        case L'\\': out.push_back(L'\\'); break;
        case L'/': out.push_back(L'/'); break;
        case L'b': out.push_back(L'\b'); break;
        case L'f': out.push_back(L'\f'); break;
        case L'n': out.push_back(L'\n'); break;
        case L'r': out.push_back(L'\r'); break;
        case L't': out.push_back(L'\t'); break;
        case L'u': {
            if (pos + 4 > text.size()) {
                return out;
            }
            int value = 0;
            bool valid = true;
            for (int i = 0; i < 4; ++i) {
                int digit = hex_digit(text[pos + i]);
                if (digit < 0) {
                    valid = false;
                    break;
                }
                value = value * 16 + digit;
            }
            pos += 4;
            if (!valid) {
                break;
            }
            wchar_t first = static_cast<wchar_t>(value);
            if (first >= 0xD800 && first <= 0xDBFF && pos + 6 <= text.size() && text[pos] == L'\\' && text[pos + 1] == L'u') {
                int low = 0;
                bool low_valid = true;
                for (int i = 0; i < 4; ++i) {
                    int digit = hex_digit(text[pos + 2 + i]);
                    if (digit < 0) {
                        low_valid = false;
                        break;
                    }
                    low = low * 16 + digit;
                }
                if (low_valid && low >= 0xDC00 && low <= 0xDFFF) {
                    pos += 6;
                    out.push_back(first);
                    out.push_back(static_cast<wchar_t>(low));
                    break;
                }
            }
            out.push_back(first);
            break;
        }
        default:
            out.push_back(esc);
            break;
        }
    }
    return L"";
}

long long json_int_value(const std::wstring& text, const wchar_t* key) {
    std::wstring needle = L"\"";
    needle += key;
    needle += L"\"";
    size_t pos = text.find(needle);
    if (pos == std::wstring::npos) {
        return 0;
    }
    pos = text.find(L':', pos + needle.size());
    if (pos == std::wstring::npos) {
        return 0;
    }
    ++pos;
    while (pos < text.size() && iswspace(text[pos])) {
        ++pos;
    }
    bool negative = false;
    if (pos < text.size() && text[pos] == L'-') {
        negative = true;
        ++pos;
    }
    long long value = 0;
    bool any = false;
    while (pos < text.size() && text[pos] >= L'0' && text[pos] <= L'9') {
        any = true;
        value = value * 10 + (text[pos] - L'0');
        ++pos;
    }
    return any ? (negative ? -value : value) : 0;
}

std::wstring long_path_form(std::wstring path) {
    DWORD required = GetLongPathNameW(path.c_str(), nullptr, 0);
    if (required == 0) {
        return path;
    }
    std::wstring output(required, L'\0');
    DWORD written = GetLongPathNameW(path.c_str(), output.data(), required);
    if (written == 0 || written >= required) {
        return path;
    }
    output.resize(written);
    return output;
}

std::wstring normalize_path_for_compare(std::wstring path) {
    std::replace(path.begin(), path.end(), L'/', L'\\');
    while (!path.empty() && path.back() == L'\\' && path.size() > 3) {
        path.pop_back();
    }
    path = long_path_form(path);
    std::transform(path.begin(), path.end(), path.begin(), [](wchar_t ch) { return static_cast<wchar_t>(towlower(ch)); });
    return path;
}

bool same_path(const std::wstring& left, const std::wstring& right) {
    return normalize_path_for_compare(left) == normalize_path_for_compare(right);
}

bool valid_loopback_gateway(const std::wstring& gateway) {
    return gateway.rfind(L"http://127.", 0) == 0 ||
        gateway.rfind(L"http://localhost", 0) == 0 ||
        gateway.rfind(L"http://[::1]", 0) == 0;
}

bool pid_alive(long long pid) {
    if (pid <= 0 || pid > 0xffffffffLL) {
        return false;
    }
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (!process) {
        return false;
    }
    DWORD code = 0;
    BOOL ok = GetExitCodeProcess(process, &code);
    CloseHandle(process);
    return ok && code == STILL_ACTIVE;
}

struct RuntimeCandidate {
    std::wstring workspace;
    std::wstring state_dir;
    std::wstring gateway;
    long long pid = 0;
    FILETIME write_time{};
};

bool read_runtime_candidate(const std::wstring& runtime_path, const FILETIME& write_time, RuntimeCandidate* candidate) {
    std::string bytes;
    if (!read_small_file(runtime_path, &bytes)) {
        return false;
    }
    std::wstring text = utf8_to_wide(bytes);
    RuntimeCandidate item;
    item.workspace = json_string_value(text, L"workspace");
    item.state_dir = json_string_value(text, L"stateDir");
    item.gateway = json_string_value(text, L"gateway");
    item.pid = json_int_value(text, L"pid");
    item.write_time = write_time;
    if (!valid_loopback_gateway(item.gateway) || !pid_alive(item.pid)) {
        return false;
    }
    *candidate = item;
    return true;
}

void consider_candidate(const std::wstring& runtime_path, const FILETIME& write_time, std::vector<RuntimeCandidate>* candidates) {
    RuntimeCandidate item;
    if (!read_runtime_candidate(runtime_path, write_time, &item)) {
        return;
    }
    std::wstring key = normalize_path_for_compare(item.state_dir.empty() ? runtime_path : item.state_dir);
    for (const RuntimeCandidate& existing : *candidates) {
        std::wstring existing_key = normalize_path_for_compare(existing.state_dir.empty() ? existing.gateway : existing.state_dir);
        if (existing_key == key) {
            return;
        }
    }
    candidates->push_back(item);
}

void scan_state_root(const std::wstring& root, std::vector<RuntimeCandidate>* candidates) {
    WIN32_FIND_DATAW data{};
    HANDLE find = FindFirstFileW((root + L"\\*").c_str(), &data);
    if (find == INVALID_HANDLE_VALUE) {
        return;
    }
    do {
        if (!(data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) {
            continue;
        }
        if (wcscmp(data.cFileName, L".") == 0 || wcscmp(data.cFileName, L"..") == 0) {
            continue;
        }
        consider_candidate(root + L"\\" + data.cFileName + L"\\runtime.json", data.ftLastWriteTime, candidates);
    } while (FindNextFileW(find, &data));
    FindClose(find);
}

bool discover_gateway(const std::wstring& workspace_dir, const std::wstring& state_dir_arg, std::wstring* gateway_out) {
    std::vector<RuntimeCandidate> candidates;
    std::wstring explicit_state = state_dir_arg.empty() ? get_env(L"ALLHARNESS_STATE_DIR") : state_dir_arg;
    if (!explicit_state.empty()) {
        WIN32_FILE_ATTRIBUTE_DATA attrs{};
        std::wstring runtime_path = explicit_state + L"\\runtime.json";
        if (GetFileAttributesExW(runtime_path.c_str(), GetFileExInfoStandard, &attrs)) {
            consider_candidate(runtime_path, attrs.ftLastWriteTime, &candidates);
            if (!candidates.empty()) {
                *gateway_out = candidates.front().gateway;
                return true;
            }
        }
    }

    std::wstring home = get_env(L"USERPROFILE");
    if (home.empty()) {
        home = get_env(L"HOMEDRIVE") + get_env(L"HOMEPATH");
    }
    if (!home.empty()) {
        scan_state_root(home + L"\\.allharness\\state", &candidates);
        scan_state_root(home + L"\\.scopebaton\\state", &candidates);
        scan_state_root(home + L"\\.agentmux\\state", &candidates);
    }
    if (candidates.empty()) {
        return false;
    }

    int newest_any = -1;
    int newest_matching = -1;
    for (int i = 0; i < static_cast<int>(candidates.size()); ++i) {
        const RuntimeCandidate& item = candidates[static_cast<size_t>(i)];
        if (newest_any < 0 || CompareFileTime(&item.write_time, &candidates[static_cast<size_t>(newest_any)].write_time) > 0) {
            newest_any = i;
        }
        if (!item.workspace.empty() && same_path(item.workspace, workspace_dir)) {
            if (newest_matching < 0 || CompareFileTime(&item.write_time, &candidates[static_cast<size_t>(newest_matching)].write_time) > 0) {
                newest_matching = i;
            }
        }
    }
    if (newest_matching >= 0) {
        *gateway_out = candidates[static_cast<size_t>(newest_matching)].gateway;
        return true;
    }
    if (candidates.size() == 1 && newest_any >= 0) {
        *gateway_out = candidates[static_cast<size_t>(newest_any)].gateway;
        return true;
    }
    return false;
}

std::wstring cockpit_url(std::wstring gateway) {
    while (!gateway.empty() && gateway.back() == L'/') {
        gateway.pop_back();
    }
    return gateway + L"/_board";
}

bool start_tray_runtime(AppState* state, std::wstring* error) {
    const std::wstring& exe_dir = state->exe_dir;
    std::wstring tray = exe_dir + L"\\allharnessw.exe";
    if (GetFileAttributesW(tray.c_str()) == INVALID_FILE_ATTRIBUTES) {
        *error = L"allharnessw.exe was not found beside the client.";
        return false;
    }
    std::wstring args = L"--no-browser";
    if (!state->forwarded_args.empty()) {
        args += L" " + state->forwarded_args;
    }
    if (!start_process(tray, args, exe_dir)) {
        *error = L"Could not start the local AllHarness runtime.";
        return false;
    }
    return true;
}

bool ensure_gateway_ready(AppState* state, std::wstring* gateway, std::wstring* error) {
    if (discover_gateway(state->workspace, state->state_dir_arg, gateway)) {
        return true;
    }
    if (!start_tray_runtime(state, error)) {
        return false;
    }
    DWORD start = GetTickCount();
    while (GetTickCount() - start < 30000) {
        if (discover_gateway(state->workspace, state->state_dir_arg, gateway)) {
            return true;
        }
        Sleep(200);
    }
    *error = L"The local AllHarness runtime did not become ready within 30 seconds.";
    return false;
}


void parse_client_command_line(AppState* state) {
    state->workspace = state->exe_dir;
    int argc = 0;
    LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) {
        state->forwarded_args = L"--workspace " + quote_arg(state->workspace);
        return;
    }
    std::vector<std::wstring> parts;
    bool has_workspace = false;
    for (int i = 1; i < argc; ++i) {
        std::wstring arg = argv[i];
        if (arg == L"--open-browser") {
            continue;
        }
        if (arg == L"--workspace" && i + 1 < argc) {
            has_workspace = true;
            state->workspace = argv[i + 1];
        } else if (arg.rfind(L"--workspace=", 0) == 0) {
            has_workspace = true;
            state->workspace = arg.substr(wcslen(L"--workspace="));
        }
        if (arg == L"--state-dir" && i + 1 < argc) {
            state->state_dir_arg = argv[i + 1];
        } else if (arg.rfind(L"--state-dir=", 0) == 0) {
            state->state_dir_arg = arg.substr(wcslen(L"--state-dir="));
        }
        parts.push_back(arg);
    }
    if (!has_workspace) {
        parts.push_back(L"--workspace");
        parts.push_back(state->workspace);
    }
    std::wstring joined;
    for (const std::wstring& part : parts) {
        if (!joined.empty()) {
            joined.push_back(L' ');
        }
        joined += quote_arg(part);
    }
    state->forwarded_args = joined;
    LocalFree(argv);
}

DWORD WINAPI runtime_worker_main(LPVOID parameter) {
    AppState* state = static_cast<AppState*>(parameter);
    std::wstring gateway;
    std::wstring error;
    bool ok = ensure_gateway_ready(state, &gateway, &error);
    EnterCriticalSection(&state->lock);
    if (ok) {
        state->gateway_url = gateway;
        state->gateway_ready = true;
    } else {
        state->startup_error = error;
    }
    LeaveCriticalSection(&state->lock);
    if (!ok) {
        append_log(L"runtime startup failed: " + error);
    }
    PostMessageW(state->hwnd, WM_APP_GATEWAY_READY, ok ? 1 : 0, 0);
    return 0;
}

std::wstring html_escape(const std::wstring& input) {
    std::wstring out;
    for (wchar_t ch : input) {
        switch (ch) {
        case L'&': out += L"&amp;"; break;
        case L'<': out += L"&lt;"; break;
        case L'>': out += L"&gt;"; break;
        case L'"': out += L"&quot;"; break;
        default: out.push_back(ch); break;
        }
    }
    return out;
}

std::wstring error_html(const std::wstring& message) {
    std::wstring html = LR"HTML(<!doctype html><html><head><meta charset="utf-8"><title>AllHarness</title><style>body{margin:0;background:#0c1017;color:#e5e7eb;font-family:'Segoe UI',Arial,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh}.box{max-width:560px;padding:32px}h1{font-size:22px;margin:0 0 12px}p{color:#aeb6c2;line-height:1.55}code{color:#c7d2fe}</style></head><body><div class="box"><h1>AllHarness could not start</h1><p>)HTML";
    html += html_escape(message);
    html += LR"HTML(</p><p>Check <code>tray.log</code> in the AllHarness state directory for the detailed gateway error.</p></div></body></html>)HTML";
    return html;
}

void resize_webview(AppState* state) {
    if (!state->controller || !state->hwnd) {
        return;
    }
    RECT bounds{};
    GetClientRect(state->hwnd, &bounds);
    state->controller->put_Bounds(bounds);
}

void navigate_current_target(AppState* state) {
    if (!state->webview) {
        return;
    }
    EnterCriticalSection(&state->lock);
    bool ready = state->gateway_ready;
    std::wstring gateway = state->gateway_url;
    std::wstring error = state->startup_error;
    LeaveCriticalSection(&state->lock);
    if (ready) {
        state->webview->Navigate(cockpit_url(gateway).c_str());
    } else if (!error.empty()) {
        state->webview->NavigateToString(error_html(error).c_str());
    } else {
        state->webview->NavigateToString(kLoadingHtml);
    }
}

void post_webview_failure(AppState* state, HRESULT hr) {
    PostMessageW(state->hwnd, WM_APP_WEBVIEW_FAILED, static_cast<WPARAM>(static_cast<UINT>(hr)), 0);
}

class ControllerCompletedHandler final : public ICoreWebView2CreateCoreWebView2ControllerCompletedHandler {
public:
    explicit ControllerCompletedHandler(AppState* state) : state_(state) {}

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** object) override {
        if (!object) {
            return E_POINTER;
        }
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ICoreWebView2CreateCoreWebView2ControllerCompletedHandler)) {
            *object = static_cast<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler*>(this);
            AddRef();
            return S_OK;
        }
        *object = nullptr;
        return E_NOINTERFACE;
    }

    ULONG STDMETHODCALLTYPE AddRef() override {
        return static_cast<ULONG>(InterlockedIncrement(&refs_));
    }

    ULONG STDMETHODCALLTYPE Release() override {
        ULONG refs = static_cast<ULONG>(InterlockedDecrement(&refs_));
        if (refs == 0) {
            delete this;
        }
        return refs;
    }

    HRESULT STDMETHODCALLTYPE Invoke(HRESULT error_code, ICoreWebView2Controller* result) override {
        if (FAILED(error_code) || !result) {
            post_webview_failure(state_, FAILED(error_code) ? error_code : E_FAIL);
            return S_OK;
        }
        result->AddRef();
        if (state_->controller) {
            state_->controller->Close();
            state_->controller->Release();
        }
        state_->controller = result;
        ICoreWebView2* webview = nullptr;
        HRESULT hr = result->get_CoreWebView2(&webview);
        if (FAILED(hr) || !webview) {
            post_webview_failure(state_, FAILED(hr) ? hr : E_FAIL);
            return S_OK;
        }
        if (state_->webview) {
            state_->webview->Release();
        }
        state_->webview = webview;
        ICoreWebView2Settings* settings = nullptr;
        if (SUCCEEDED(webview->get_Settings(&settings)) && settings) {
            settings->put_IsScriptEnabled(TRUE);
            settings->put_AreDefaultScriptDialogsEnabled(TRUE);
            settings->put_IsWebMessageEnabled(TRUE);
            settings->put_IsStatusBarEnabled(FALSE);
            settings->put_AreDevToolsEnabled(FALSE);
            settings->put_AreDefaultContextMenusEnabled(TRUE);
            settings->Release();
        }
        state_->webview_ready = true;
        resize_webview(state_);
        navigate_current_target(state_);
        return S_OK;
    }

private:
    AppState* state_;
    volatile LONG refs_ = 1;
};

class EnvironmentCompletedHandler final : public ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler {
public:
    explicit EnvironmentCompletedHandler(AppState* state) : state_(state) {}

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** object) override {
        if (!object) {
            return E_POINTER;
        }
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler)) {
            *object = static_cast<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler*>(this);
            AddRef();
            return S_OK;
        }
        *object = nullptr;
        return E_NOINTERFACE;
    }

    ULONG STDMETHODCALLTYPE AddRef() override {
        return static_cast<ULONG>(InterlockedIncrement(&refs_));
    }

    ULONG STDMETHODCALLTYPE Release() override {
        ULONG refs = static_cast<ULONG>(InterlockedDecrement(&refs_));
        if (refs == 0) {
            delete this;
        }
        return refs;
    }

    HRESULT STDMETHODCALLTYPE Invoke(HRESULT error_code, ICoreWebView2Environment* result) override {
        if (FAILED(error_code) || !result) {
            post_webview_failure(state_, FAILED(error_code) ? error_code : E_FAIL);
            return S_OK;
        }
        result->AddRef();
        if (state_->environment) {
            state_->environment->Release();
        }
        state_->environment = result;
        auto* handler = new ControllerCompletedHandler(state_);
        HRESULT hr = result->CreateCoreWebView2Controller(state_->hwnd, handler);
        handler->Release();
        if (FAILED(hr)) {
            post_webview_failure(state_, hr);
        }
        return S_OK;
    }

private:

    AppState* state_;
    volatile LONG refs_ = 1;
};

std::wstring webview_user_data_folder() {
    std::wstring root = local_app_data_dir();
    CreateDirectoryW(root.c_str(), nullptr);
    std::wstring folder = root + L"\\WebView2";
    CreateDirectoryW(folder.c_str(), nullptr);
    return folder;
}

bool initialize_webview(AppState* state) {
    std::wstring loader_path = state->exe_dir + L"\\WebView2Loader.dll";
    HMODULE module = LoadLibraryW(loader_path.c_str());
    if (!module) {
        append_log(L"WebView2Loader.dll not found or could not be loaded: " + loader_path);
        state->webview_unavailable = true;
        return false;
    }
    auto create = reinterpret_cast<CreateEnvironmentWithOptionsFn>(GetProcAddress(module, "CreateCoreWebView2EnvironmentWithOptions"));
    if (!create) {
        append_log(L"CreateCoreWebView2EnvironmentWithOptions export missing");
        state->webview_unavailable = true;
        return false;
    }
    state->webview_loader = module;
    std::wstring user_data = webview_user_data_folder();
    auto* handler = new EnvironmentCompletedHandler(state);
    HRESULT hr = create(nullptr, user_data.c_str(), nullptr, handler);
    handler->Release();
    if (FAILED(hr)) {
        append_log(L"WebView2 environment creation failed");
        state->webview_unavailable = true;
        return false;
    }
    return true;
}

bool create_process_with_optional_args(const std::wstring& exe, const std::wstring& args) {
    return start_process(exe, args, L"");
}

bool open_edge_app_mode(const std::wstring& url) {
    std::vector<std::wstring> roots;
    std::wstring pf86 = get_env(L"ProgramFiles(x86)");
    std::wstring pf = get_env(L"ProgramFiles");
    std::wstring local = get_env(L"LOCALAPPDATA");
    if (!pf86.empty()) roots.push_back(pf86 + L"\\Microsoft\\Edge\\Application\\msedge.exe");
    if (!pf.empty()) roots.push_back(pf + L"\\Microsoft\\Edge\\Application\\msedge.exe");
    if (!local.empty()) roots.push_back(local + L"\\Microsoft\\Edge\\Application\\msedge.exe");
    if (!pf86.empty()) roots.push_back(pf86 + L"\\Google\\Chrome\\Application\\chrome.exe");
    if (!pf.empty()) roots.push_back(pf + L"\\Google\\Chrome\\Application\\chrome.exe");
    if (!local.empty()) roots.push_back(local + L"\\Google\\Chrome\\Application\\chrome.exe");
    for (const std::wstring& browser : roots) {
        if (GetFileAttributesW(browser.c_str()) == INVALID_FILE_ATTRIBUTES) {
            continue;
        }
        if (create_process_with_optional_args(browser, quote_arg(L"--app=" + url))) {
            return true;
        }
    }
    HINSTANCE result = ShellExecuteW(nullptr, L"open", url.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
    return reinterpret_cast<INT_PTR>(result) > 32;
}

void open_fallback_if_needed(AppState* state) {
    if (state->fallback_opened || !state->webview_unavailable) {
        return;
    }
    EnterCriticalSection(&state->lock);
    bool ready = state->gateway_ready;
    std::wstring gateway = state->gateway_url;
    LeaveCriticalSection(&state->lock);
    if (!ready) {
        return;
    }
    state->fallback_opened = true;
    append_log(L"opening fallback browser app window");
    if (open_edge_app_mode(cockpit_url(gateway)) && state->hwnd) {
        DestroyWindow(state->hwnd);
    }
}

void release_webview(AppState* state) {
    if (state->webview) {
        state->webview->Release();
        state->webview = nullptr;
    }
    if (state->controller) {
        state->controller->Close();
        state->controller->Release();
        state->controller = nullptr;
    }
    if (state->environment) {
        state->environment->Release();
        state->environment = nullptr;
    }
}

LRESULT CALLBACK client_window_proc(HWND hwnd, UINT message, WPARAM wparam, LPARAM lparam) {
    AppState* state = nullptr;
    if (message == WM_NCCREATE) {
        auto* create = reinterpret_cast<CREATESTRUCTW*>(lparam);
        state = static_cast<AppState*>(create->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(state));
    } else {
        state = reinterpret_cast<AppState*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    }
    if (!state) {
        return DefWindowProcW(hwnd, message, wparam, lparam);
    }

    switch (message) {
    case WM_SIZE:
        resize_webview(state);
        return 0;
    case WM_APP_GATEWAY_READY:
        if (wparam == 1) {
            if (state->webview_ready) {
                navigate_current_target(state);
            }
            open_fallback_if_needed(state);
        } else {
            EnterCriticalSection(&state->lock);
            std::wstring error = state->startup_error;
            LeaveCriticalSection(&state->lock);
            if (state->webview_ready) {
                navigate_current_target(state);
            } else {
                MessageBoxW(hwnd, error.empty() ? L"The local AllHarness runtime could not be started." : error.c_str(), kWindowTitle, MB_OK | MB_ICONERROR);
            }
        }
        return 0;
    case WM_APP_WEBVIEW_FAILED:
        state->webview_unavailable = true;
        append_log(L"WebView2 initialization failed");
        open_fallback_if_needed(state);
        return 0;
    case WM_DPICHANGED: {
        auto* suggested = reinterpret_cast<RECT*>(lparam);
        SetWindowPos(hwnd, nullptr, suggested->left, suggested->top, suggested->right - suggested->left, suggested->bottom - suggested->top, SWP_NOZORDER | SWP_NOACTIVATE);
        return 0;
    }
    case WM_DESTROY:
        release_webview(state);
        PostQuitMessage(0);
        return 0;
    default:
        return DefWindowProcW(hwnd, message, wparam, lparam);
    }
}

bool activate_existing_instance() {
    HWND existing = FindWindowW(kWindowClassName, nullptr);
    if (!existing) {
        return false;
    }
    if (IsIconic(existing)) {
        ShowWindow(existing, SW_RESTORE);
    }
    SetForegroundWindow(existing);
    return true;
}

}  // namespace

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, PWSTR, int show_command) {
    HRESULT com_hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    bool com_initialized = SUCCEEDED(com_hr);
    if (com_hr == RPC_E_CHANGED_MODE) {
        com_initialized = false;
    }

    HANDLE single_instance = CreateMutexW(nullptr, TRUE, kSingleInstanceMutex);
    if (single_instance && GetLastError() == ERROR_ALREADY_EXISTS) {
        if (activate_existing_instance()) {
            CloseHandle(single_instance);
            if (com_initialized) {
                CoUninitialize();
            }
            return 0;
        }
    }

    static AppState state;
    InitializeCriticalSection(&state.lock);
    state.instance = instance;
    state.exe_dir = module_dir(instance);
    parse_client_command_line(&state);

    HICON icon = LoadIconW(instance, L"IDI_APP");
    if (!icon) {
        icon = LoadIconW(nullptr, IDI_APPLICATION);
    }

    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.style = CS_HREDRAW | CS_VREDRAW;
    wc.lpfnWndProc = client_window_proc;
    wc.hInstance = instance;
    wc.hIcon = icon;
    wc.hIconSm = icon;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
    wc.lpszClassName = kWindowClassName;
    if (!RegisterClassExW(&wc)) {
        MessageBoxW(nullptr, L"Could not register the AllHarness client window class.", kWindowTitle, MB_OK | MB_ICONERROR);
        if (single_instance) CloseHandle(single_instance);
        if (com_initialized) CoUninitialize();
        return 2;
    }

    RECT desired{0, 0, 1280, 840};
    AdjustWindowRectEx(&desired, WS_OVERLAPPEDWINDOW, FALSE, 0);
    int width = desired.right - desired.left;
    int height = desired.bottom - desired.top;
    int screen_width = GetSystemMetrics(SM_CXSCREEN);
    int screen_height = GetSystemMetrics(SM_CYSCREEN);
    int x = std::max(0, (screen_width - width) / 2);
    int y = std::max(0, (screen_height - height) / 2);

    state.hwnd = CreateWindowExW(
        0,
        kWindowClassName,
        kWindowTitle,
        WS_OVERLAPPEDWINDOW,
        x,
        y,
        width,
        height,
        nullptr,
        nullptr,
        instance,
        &state);
    if (!state.hwnd) {
        MessageBoxW(nullptr, L"Could not create the AllHarness client window.", kWindowTitle, MB_OK | MB_ICONERROR);
        if (single_instance) CloseHandle(single_instance);
        if (com_initialized) CoUninitialize();
        return 2;
    }

    ShowWindow(state.hwnd, show_command);
    UpdateWindow(state.hwnd);

    initialize_webview(&state);
    HANDLE worker = CreateThread(nullptr, 0, runtime_worker_main, &state, 0, nullptr);
    if (!worker) {
        EnterCriticalSection(&state.lock);
        state.startup_error = L"Could not create the runtime startup worker.";
        LeaveCriticalSection(&state.lock);
        PostMessageW(state.hwnd, WM_APP_GATEWAY_READY, 0, 0);
    } else {
        CloseHandle(worker);
    }

    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    release_webview(&state);
    DeleteCriticalSection(&state.lock);
    if (state.webview_loader) {
        FreeLibrary(state.webview_loader);
        state.webview_loader = nullptr;
    }
    if (single_instance) {
        CloseHandle(single_instance);
    }
    if (com_initialized) {
        CoUninitialize();
    }
    return 0;
}
