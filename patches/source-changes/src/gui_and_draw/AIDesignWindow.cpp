//
// OpenVSP R2 AI Design Window implementation.
// Released under the NASA Open Source Agreement (NOSA) version 1.3.
//

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <shellapi.h>
#include <wincrypt.h>

#pragma comment(lib, "crypt32.lib")
#pragma comment(lib, "shell32.lib")

#include "AIDesignWindow.h"
#include "AIForwardPanels.h"
#include "LocalizationMgr.h"

#include <FL/Fl.H>
#include <FL/Fl_Box.H>
#include <FL/Fl_Button.H>
#include <FL/Fl_Choice.H>
#include <FL/Fl_Check_Button.H>
#include <FL/Fl_Group.H>
#include <FL/Fl_Input.H>
#include <FL/Fl_Input_Choice.H>
#include <FL/Fl_Multiline_Input.H>
#include <FL/Fl_Native_File_Chooser.H>
#include <FL/Fl_Output.H>
#include <FL/Fl_Tabs.H>
#include <FL/Fl_Text_Display.H>
#include <FL/Fl_Return_Button.H>
#include <FL/fl_ask.H>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cctype>
#include <cstring>
#include <ctime>
#include <fstream>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace
{

struct ProviderPreset
{
    const char* label;
    const char* id;
    const char* base_url;
    const char* default_model;
    const char* builtin_models;   // comma separated fallback list
};

const ProviderPreset kProviders[] =
{
    { "DeepSeek", "deepseek", "https://api.deepseek.com", "deepseek-flash",
      "deepseek-flash,deepseek-v4-pro" },
    { "GLM (智谱)", "glm", "https://open.bigmodel.cn/api/paas/v4", "glm-5.3",
      "glm-5.3,glm-5.3-flash,glm-5.3-flashx,glm-5.2" },
    { "Kimi (月之暗面)", "kimi", "https://api.kimi.com/coding/v1", "kimi-k3.1-pro",
      "kimi-k3.1-pro,kimi-k3.1-pro-highspeed,kimi-k3,kimi-k2.7-code,kimi-k2.6" },
    { "GPT (OpenAI)", "openai", "https://api.openai.com/v1", "gpt-6-astra",
      "gpt-6-astra,gpt-5.6-sol,gpt-5.6-terra,gpt-5.6-luna" },
    { "自定义 · Custom", "custom", "", "", "" },
};

const int kProviderCount = static_cast<int>( sizeof( kProviders ) / sizeof( kProviders[0] ) );

std::string MenuSafeUrl( const std::string& url )
{
    // FLTK 菜单用 '/' 表示子菜单；显示 URL 时换成全角斜杠，避免被拆成子菜单。
    std::string text;
    text.reserve( url.size() + 8 );
    for ( char c : url )
    {
        if ( c == '/' )
        {
            text += "\xEF\xBC\x8F";  // 全角斜杠，避免 FLTK 菜单把 URL 拆成子菜单
        }
        else
        {
            text += c;
        }
    }
    return text;
}

std::vector<std::string> ProviderBaseUrls( int provider_index )
{
    if ( provider_index < 0 || provider_index >= kProviderCount )
    {
        provider_index = 0;
    }
    const std::string id = kProviders[provider_index].id;
    std::vector<std::string> urls;
    if ( id == "glm" )
    {
        urls.push_back( "https://open.bigmodel.cn/api/paas/v4" );
    }
    else if ( id == "kimi" )
    {
        // 第一个：Kimi Code 编码接口；第二个：月之暗面普通 API。
        urls.push_back( "https://api.kimi.com/coding/v1" );
        urls.push_back( "https://api.moonshot.cn/v1" );
    }
    else if ( kProviders[provider_index].base_url
              && kProviders[provider_index].base_url[0] )
    {
        urls.push_back( kProviders[provider_index].base_url );
    }
    return urls;
}

std::vector<std::string> ProviderBaseLabels( int provider_index )
{
    const std::vector<std::string> urls = ProviderBaseUrls( provider_index );
    const std::string id = ( provider_index >= 0 && provider_index < kProviderCount )
                               ? kProviders[provider_index].id : "";
    std::vector<std::string> labels;
    for ( size_t i = 0; i < urls.size(); ++i )
    {
        std::string prefix;
        if ( id == "kimi" )
        {
            prefix = ( i == 0 ) ? "Kimi Code（默认）: " : "月之暗面 API: ";
        }
        else if ( id == "glm" )
        {
            prefix = "GLM（默认）: ";
        }
        else if ( id == "deepseek" )
        {
            prefix = "DeepSeek（默认）: ";
        }
        else if ( id == "openai" )
        {
            prefix = "OpenAI（默认）: ";
        }
        labels.push_back( prefix + MenuSafeUrl( urls[i] ) );
    }
    return labels;
}

void AddModelMenuItem( Fl_Input_Choice* choice, const std::string& model_id )
{
    if ( !choice || model_id.empty() )
    {
        return;
    }
    Fl_Menu_Button* mb = choice->menubutton();
    if ( mb )
    {
        const int pos = ( mb->size() > 0 ) ? ( mb->size() - 1 ) : 0;
        const int idx = mb->insert( pos, "model", 0, nullptr, nullptr, 0 );
        if ( idx >= 0 )
        {
            mb->replace( idx, model_id.c_str() );
            return;
        }
    }
    std::string escaped;
    escaped.reserve( model_id.size() + 8 );
    for ( char c : model_id )
    {
        if ( c == '/' || c == '\\' || c == '&' || c == '_' )
        {
            escaped.push_back( '\\' );
        }
        escaped.push_back( c );
    }
    choice->add( escaped.c_str() );
}

void WipeString( std::string& s )
{
    if ( !s.empty() )
    {
        SecureZeroMemory( &s[0], s.size() );
        s.clear();
    }
}

void WipeWString( std::wstring& s )
{
    if ( !s.empty() )
    {
        SecureZeroMemory( &s[0], s.size() * sizeof( wchar_t ) );
        s.clear();
    }
}

std::string StripLineBreaks( std::string value )
{
    value.erase( std::remove_if( value.begin(), value.end(),
                                 []( char c ) { return c == '\r' || c == '\n'; } ),
                 value.end() );
    return value;
}

AIDesignWindow* g_AIDesignWindow = nullptr;

std::wstring Widen( const std::string& value )
{
    if ( value.empty() )
    {
        return std::wstring();
    }
    const int needed = MultiByteToWideChar( CP_UTF8, 0, value.c_str(), -1, nullptr, 0 );
    if ( needed <= 0 )
    {
        return std::wstring();
    }
    std::wstring result( static_cast<size_t>( needed ), L'\0' );
    MultiByteToWideChar( CP_UTF8, 0, value.c_str(), -1, &result[0], needed );
    if ( !result.empty() && result.back() == L'\0' )
    {
        result.pop_back();
    }
    return result;
}

std::string Narrow( const std::wstring& value )
{
    if ( value.empty() )
    {
        return std::string();
    }
    const int needed = WideCharToMultiByte( CP_UTF8, 0, value.c_str(), -1, nullptr, 0,
                                            nullptr, nullptr );
    if ( needed <= 0 )
    {
        return std::string();
    }
    std::string result( static_cast<size_t>( needed ), '\0' );
    WideCharToMultiByte( CP_UTF8, 0, value.c_str(), -1, &result[0], needed, nullptr, nullptr );
    if ( !result.empty() && result.back() == '\0' )
    {
        result.pop_back();
    }
    return result;
}

std::string GetEnvUtf8( const char* name )
{
    const DWORD needed = GetEnvironmentVariableW( Widen( name ).c_str(), nullptr, 0 );
    if ( needed == 0 )
    {
        return std::string();
    }
    std::vector<wchar_t> buffer( static_cast<size_t>( needed ) + 1, L'\0' );
    GetEnvironmentVariableW( Widen( name ).c_str(), buffer.data(),
                             static_cast<DWORD>( buffer.size() ) );
    return Narrow( buffer.data() );
}

bool FileExists( const std::string& path )
{
    if ( path.empty() )
    {
        return false;
    }
    const DWORD attr = GetFileAttributesW( Widen( path ).c_str() );
    return attr != INVALID_FILE_ATTRIBUTES && !( attr & FILE_ATTRIBUTE_DIRECTORY );
}

std::string NormalizePathForCompare( const std::string& path )
{
    std::string value = path;
    std::replace( value.begin(), value.end(), '/', '\\' );
    std::transform( value.begin(), value.end(), value.begin(),
                    []( unsigned char c ) { return static_cast<char>( std::tolower( c ) ); } );
    return value;
}

bool IsStorePythonAliasPath( const std::string& path )
{
    // Microsoft Store 的 python.exe / python3.exe 是 App Execution Alias：
    // 常见位置是 %LOCALAPPDATA%\Microsoft\WindowsApps，0 字节且带重解析点。
    return NormalizePathForCompare( path ).find( "\\microsoft\\windowsapps\\" )
           != std::string::npos;
}

bool IsLoopbackModelUrl( std::string url )
{
    std::transform( url.begin(), url.end(), url.begin(),
                    []( unsigned char c ) { return static_cast<char>( std::tolower( c ) ); } );
    if ( url.compare( 0, 7, "http://" ) == 0 ) url.erase( 0, 7 );
    else if ( url.compare( 0, 8, "https://" ) == 0 ) url.erase( 0, 8 );
    const std::string authority = url.substr( 0, url.find_first_of( "/?#" ) );
    const size_t port = authority.find( ':', authority.compare( 0, 5, "[::1]" ) == 0 ? 5 : 0 );
    if ( port != std::string::npos && ( port + 1 == authority.size() ||
         authority.find_first_not_of( "0123456789", port + 1 ) != std::string::npos ) )
    {
        return false;
    }
    const std::string host = authority.substr( 0, port );
    return host == "localhost" || host == "127.0.0.1" || host == "[::1]";
}

bool IsUsablePythonPath( const std::string& path )
{
    if ( path.empty() || !FileExists( path ) )
    {
        return false;
    }
    if ( IsStorePythonAliasPath( path ) )
    {
        return false;
    }
    const std::wstring wide = Widen( path );
    const DWORD attr = GetFileAttributesW( wide.c_str() );
    if ( attr == INVALID_FILE_ATTRIBUTES || ( attr & FILE_ATTRIBUTE_DIRECTORY ) )
    {
        return false;
    }
    // Follow legitimate symlink/junction shims (e.g. scoop/pyenv/conda) and verify
    // the resolved target is a readable, non-empty executable outside WindowsApps.
    HANDLE handle = CreateFileW( wide.c_str(), GENERIC_READ,
                                 FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                 nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr );
    if ( handle == INVALID_HANDLE_VALUE )
    {
        return false;
    }
    LARGE_INTEGER file_size{};
    const bool size_ok = GetFileSizeEx( handle, &file_size ) && file_size.QuadPart > 0;
    bool target_is_store = false;
    wchar_t final_path[1024] = {};
    const DWORD final_len = GetFinalPathNameByHandleW(
        handle, final_path, static_cast<DWORD>( sizeof( final_path ) / sizeof( final_path[0] ) ),
        FILE_NAME_NORMALIZED );
    if ( final_len > 0 && final_len < sizeof( final_path ) / sizeof( final_path[0] ) )
    {
        target_is_store = IsStorePythonAliasPath( Narrow( std::wstring( final_path, final_len ) ) );
    }
    CloseHandle( handle );
    return size_ok && !target_is_store;
}

std::string g_PythonSource;
std::string g_PythonLastRejected;
std::string g_ProbedPython;
bool g_PythonProbePassed = false;

std::string JoinPath( const std::string& a, const std::string& b );

std::string ExplainExitCode( int code )
{
    switch ( code )
    {
    case 9009:
        return "9009 = 系统找不到可执行文件；本机很可能只有 Microsoft Store 的 python.exe 占位别名，没有真正的 Python 3.13";
    case 3221225781:
        return "0xC0000135 = 缺少 DLL（VCRuntime 或 OpenVSP Python API 依赖）";
    case 3221225785:
        return "0xC0000139 = DLL 入口点缺失；通常是 Python 版本与 cp313 的 _vsp.pyd 不匹配";
    case 3221225477:
        return "0xC0000005 = 访问冲突；请附日志和 result.json 联系开发者";
    case 1:
        return "1 = 后端脚本报错；请查看上方 [error] 和输出目录 result.json";
    default:
        return "退出码 " + std::to_string( code );
    }
}

struct CaptureResult
{
    bool started = false;
    bool timed_out = false;
    bool canceled = false;
    DWORD exit_code = 1;
    std::string output;
    std::string error;
};

std::vector<wchar_t> BuildChildEnvironmentBlock(
    const std::vector<std::pair<std::wstring, std::wstring>>& overrides,
    const std::vector<std::wstring>& unset_keys = std::vector<std::wstring>() )
{
    std::vector<std::pair<std::wstring, std::wstring>> entries;
    LPWCH raw = GetEnvironmentStringsW();
    if ( raw )
    {
        const wchar_t* cur = raw;
        while ( *cur != L'\0' )
        {
            const size_t len = std::wcslen( cur );
            if ( len > 0 )
            {
                // Windows 隐藏驱动器工作目录项形如 "=D:=D:\path"，从下标 1 起查找分隔 '='
                const wchar_t* eq = std::wcschr( cur + 1, L'=' );
                if ( eq )
                {
                    entries.emplace_back( std::wstring( cur, static_cast<size_t>( eq - cur ) ),
                                          std::wstring( eq + 1 ) );
                }
            }
            cur += len + 1;
        }
        FreeEnvironmentStringsW( raw );
    }

    for ( const std::wstring& rm : unset_keys )
    {
        entries.erase(
            std::remove_if( entries.begin(), entries.end(),
                            [&rm]( const std::pair<std::wstring, std::wstring>& item )
                            {
                                return _wcsicmp( item.first.c_str(), rm.c_str() ) == 0;
                            } ),
            entries.end() );
    }

    for ( const auto& kv : overrides )
    {
        bool replaced = false;
        for ( auto& item : entries )
        {
            if ( _wcsicmp( item.first.c_str(), kv.first.c_str() ) == 0 )
            {
                item.second = kv.second;
                replaced = true;
                break;
            }
        }
        if ( !replaced )
        {
            entries.push_back( kv );
        }
    }

    std::sort( entries.begin(), entries.end(),
               []( const std::pair<std::wstring, std::wstring>& a,
                   const std::pair<std::wstring, std::wstring>& b )
               {
                   return _wcsicmp( a.first.c_str(), b.first.c_str() ) < 0;
               } );

    std::vector<wchar_t> block;
    for ( auto& item : entries )
    {
        block.insert( block.end(), item.first.begin(), item.first.end() );
        block.push_back( L'=' );
        block.insert( block.end(), item.second.begin(), item.second.end() );
        block.push_back( L'\0' );
        WipeWString( item.second );
    }
    if ( block.empty() )
    {
        block.push_back( L'\0' );
    }
    block.push_back( L'\0' );
    return block;
}

CaptureResult RunCapture( const std::string& exe_path, const std::string& command,
                          const std::string& work_dir, DWORD timeout_ms,
                          const std::string& stdin_data = std::string(),
                          const std::atomic<bool>* cancel_flag = nullptr )
{
    CaptureResult result;
    SECURITY_ATTRIBUTES attributes;
    attributes.nLength = sizeof( attributes );
    attributes.lpSecurityDescriptor = nullptr;
    attributes.bInheritHandle = TRUE;
    HANDLE read_pipe = nullptr;
    HANDLE write_pipe = nullptr;
    if ( !CreatePipe( &read_pipe, &write_pipe, &attributes, 0 ) )
    {
        result.error = "CreatePipe failed: " + std::to_string( GetLastError() );
        return result;
    }
    SetHandleInformation( read_pipe, HANDLE_FLAG_INHERIT, 0 );

    HANDLE stdin_read = nullptr;
    HANDLE stdin_write = nullptr;
    if ( !CreatePipe( &stdin_read, &stdin_write, &attributes, 0 ) )
    {
        result.error = "CreatePipe(stdin) failed: " + std::to_string( GetLastError() );
        CloseHandle( read_pipe );
        CloseHandle( write_pipe );
        return result;
    }
    SetHandleInformation( stdin_write, HANDLE_FLAG_INHERIT, 0 );

    HANDLE job = CreateJobObjectW( nullptr, nullptr );
    if ( job )
    {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION jeli{};
        jeli.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject( job, JobObjectExtendedLimitInformation, &jeli, sizeof( jeli ) );
    }

    STARTUPINFOEXW startup_ex;
    std::memset( &startup_ex, 0, sizeof( startup_ex ) );
    startup_ex.StartupInfo.cb = sizeof( STARTUPINFOEXW );
    startup_ex.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup_ex.StartupInfo.hStdOutput = write_pipe;
    startup_ex.StartupInfo.hStdError = write_pipe;
    startup_ex.StartupInfo.hStdInput = stdin_read;

    SIZE_T attr_size = 0;
    InitializeProcThreadAttributeList( nullptr, 1, 0, &attr_size );
    std::vector<unsigned char> attr_buf( attr_size > 0 ? attr_size : 1, 0 );
    LPPROC_THREAD_ATTRIBUTE_LIST attr_list =
        reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>( attr_buf.data() );
    bool attr_initialized = false;
    bool job_bound_in_attr = false;
    if ( job && attr_size > 0
         && InitializeProcThreadAttributeList( attr_list, 1, 0, &attr_size ) )
    {
        attr_initialized = true;
        if ( UpdateProcThreadAttribute( attr_list, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST,
                                        &job, sizeof( HANDLE ), nullptr, nullptr ) )
        {
            startup_ex.lpAttributeList = attr_list;
            job_bound_in_attr = true;
        }
    }

    PROCESS_INFORMATION process;
    std::memset( &process, 0, sizeof( process ) );
    const std::wstring wide_exe = Widen( exe_path );
    std::wstring command_line = Widen( command );
    std::vector<wchar_t> buffer( command_line.begin(), command_line.end() );
    buffer.push_back( L'\0' );
    const std::wstring cwd = Widen( work_dir );

    // Do not inherit API key env vars into RPC or probe helper processes.
    std::vector<wchar_t> env_block = BuildChildEnvironmentBlock(
        {
            { L"PYTHONIOENCODING", L"utf-8" },
            { L"PYTHONUTF8", L"1" },
        },
        { L"OPENVSP_AI_API_KEY" } );

    DWORD create_flags = CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT;
    if ( job_bound_in_attr )
    {
        create_flags |= EXTENDED_STARTUPINFO_PRESENT;
    }
    else
    {
        startup_ex.StartupInfo.cb = sizeof( STARTUPINFOW );
    }

    const BOOL started = CreateProcessW(
        wide_exe.empty() ? nullptr : wide_exe.c_str(),
        buffer.data(), nullptr, nullptr, TRUE,
        create_flags,
        env_block.data(),
        cwd.empty() ? nullptr : cwd.c_str(),
        &startup_ex.StartupInfo, &process );
    if ( !env_block.empty() )
    {
        SecureZeroMemory( env_block.data(), env_block.size() * sizeof( wchar_t ) );
    }
    if ( attr_initialized )
    {
        DeleteProcThreadAttributeList( attr_list );
    }
    CloseHandle( write_pipe );
    CloseHandle( stdin_read );

    if ( !started )
    {
        result.error = "CreateProcess failed: " + std::to_string( GetLastError() );
        if ( job ) CloseHandle( job );
        CloseHandle( read_pipe );
        CloseHandle( stdin_write );
        return result;
    }
    if ( job && !job_bound_in_attr )
    {
        if ( !AssignProcessToJobObject( job, process.hProcess ) )
        {
            CloseHandle( job );
            job = nullptr;
        }
    }
    result.started = true;
    CloseHandle( process.hThread );

    std::atomic<bool> stop_write{ false };
    std::thread stdin_writer;
    if ( !stdin_data.empty() )
    {
        try
        {
            stdin_writer = std::thread( [stdin_write, &stdin_data, &stop_write]()
            {
                size_t total = 0;
                const size_t size = stdin_data.size();
                while ( total < size && !stop_write.load() )
                {
                    const DWORD chunk = static_cast<DWORD>( std::min<size_t>( 4096, size - total ) );
                    DWORD written = 0;
                    if ( !WriteFile( stdin_write, stdin_data.data() + total, chunk, &written, nullptr )
                         || written == 0 )
                    {
                        break;
                    }
                    total += written;
                }
                CloseHandle( stdin_write );
            } );
        }
        catch ( const std::exception& e )
        {
            result.error = std::string( "Failed to start stdin writer: " ) + e.what();
            if ( job ) TerminateJobObject( job, 1 );
            else TerminateProcess( process.hProcess, 1 );
            WaitForSingleObject( process.hProcess, 2000 );
            CloseHandle( stdin_write );
            CloseHandle( read_pipe );
            CloseHandle( process.hProcess );
            if ( job ) CloseHandle( job );
            result.started = false;
            return result;
        }
    }
    else
    {
        CloseHandle( stdin_write );
    }

    const ULONGLONG start = GetTickCount64();
    while ( true )
    {
        bool had_data = false;
        DWORD available = 0;
        if ( PeekNamedPipe( read_pipe, nullptr, 0, nullptr, &available, nullptr ) )
        {
            while ( available > 0 )
            {
                had_data = true;
                char chunk[4096];
                DWORD to_read = available > sizeof( chunk ) ? sizeof( chunk ) : available;
                DWORD got = 0;
                if ( !ReadFile( read_pipe, chunk, to_read, &got, nullptr ) || got == 0 )
                {
                    break;
                }
                result.output.append( chunk, got );
                available -= got;
            }
        }
        if ( cancel_flag && cancel_flag->load() )
        {
            stop_write.store( true );
            if ( job ) TerminateJobObject( job, 1 );
            else TerminateProcess( process.hProcess, 1 );
            WaitForSingleObject( process.hProcess, 2000 );
            result.canceled = true;
            break;
        }
        const DWORD wait = WaitForSingleObject( process.hProcess, had_data ? 0 : 50 );
        if ( wait == WAIT_OBJECT_0 )
        {
            break;
        }
        if ( GetTickCount64() - start > timeout_ms )
        {
            stop_write.store( true );
            if ( job ) TerminateJobObject( job, 1 );
            else TerminateProcess( process.hProcess, 1 );
            WaitForSingleObject( process.hProcess, 2000 );
            result.timed_out = true;
            break;
        }
    }
    stop_write.store( true );
    if ( stdin_writer.joinable() )
    {
        stdin_writer.join();
    }
    // Drain anything still buffered.
    DWORD available = 0;
    while ( PeekNamedPipe( read_pipe, nullptr, 0, nullptr, &available, nullptr ) && available > 0 )
    {
        char chunk[4096];
        DWORD to_read = available > sizeof( chunk ) ? sizeof( chunk ) : available;
        DWORD got = 0;
        if ( !ReadFile( read_pipe, chunk, to_read, &got, nullptr ) || got == 0 )
        {
            break;
        }
        result.output.append( chunk, got );
        available -= got;
    }
    DWORD code = 1;
    if ( !GetExitCodeProcess( process.hProcess, &code ) )
    {
        code = 1;
    }
    result.exit_code = code;
    CloseHandle( read_pipe );
    CloseHandle( process.hProcess );
    if ( job ) CloseHandle( job );
    return result;
}

std::string ProbePython( const std::string& python, const std::string& agent,
                         const std::string& ai_dir )
{
    const std::string command = "\"" + python + "\" \"" + agent + "\" --probe";
    CaptureResult captured = RunCapture( python, command, ai_dir, 8000 );
    if ( !captured.started )
    {
        return "无法启动 Python 自检：" + captured.error;
    }
    if ( captured.timed_out )
    {
        return "Python 自检超时（8 秒），解释器可能损坏或被杀毒软件拦截。";
    }
    std::string version;
    std::string executable;
    std::string missing;
    std::string vsp_api;
    std::istringstream stream( captured.output );
    std::string line;
    while ( std::getline( stream, line ) )
    {
        if ( !line.empty() && line.back() == '\r' )
        {
            line.pop_back();
        }
        if ( line.rfind( "PROBE_VERSION=", 0 ) == 0 )
        {
            version = line.substr( std::strlen( "PROBE_VERSION=" ) );
        }
        else if ( line.rfind( "PROBE_EXECUTABLE=", 0 ) == 0 )
        {
            executable = line.substr( std::strlen( "PROBE_EXECUTABLE=" ) );
        }
        else if ( line.rfind( "PROBE_MISSING=", 0 ) == 0 )
        {
            missing = line.substr( std::strlen( "PROBE_MISSING=" ) );
        }
        else if ( line.rfind( "PROBE_VSP_API=", 0 ) == 0 )
        {
            vsp_api = line.substr( std::strlen( "PROBE_VSP_API=" ) );
        }
    }
    if ( captured.exit_code != 0 || version.empty() )
    {
        std::string message = "Python 自检失败（退出码 " + std::to_string( captured.exit_code )
                            + "）。\n" + ExplainExitCode( static_cast<int>( captured.exit_code ) );
        if ( !captured.output.empty() )
        {
            message += "\n输出：" + captured.output.substr( 0, 500 );
        }
        return message;
    }
    if ( version.rfind( "3.13", 0 ) != 0 )
    {
        return "Python 版本为 " + version + "，但随包 OpenVSP Python API 是 cp313，需要 Python 3.13。\n"
               "当前解释器：" + ( executable.empty() ? python : executable );
    }
    if ( !missing.empty() )
    {
        const std::string requirements = JoinPath( ai_dir, "requirements.txt" );
        return "Python 3.13 可用，但缺少依赖：" + missing + "\n\n"
               "请在命令行执行：\n  \"" + python + "\" -m pip install -r \""
               + requirements + "\"\n\n"
               "安装完成后重新点“开始设计”。";
    }
    if ( vsp_api == "0" )
    {
        // Not fatal here: OpenVSP API may be provided through OPENVSP_ROOT at
        // process start. Keep it as an informational diagnostic.
        (void)vsp_api;
    }
    return std::string();
}

void EnsureDirectory( const std::string& path )
{
    if ( path.empty() )
    {
        return;
    }
    const std::wstring wide = Widen( path );
    std::wstring current;
    for ( size_t i = 0; i < wide.size(); ++i )
    {
        current.push_back( wide[i] );
        if ( wide[i] == L'\\' || wide[i] == L'/' || i + 1 == wide.size() )
        {
            if ( current.size() > 3 )
            {
                CreateDirectoryW( current.c_str(), nullptr );
            }
        }
    }
}

std::string JoinPath( const std::string& a, const std::string& b )
{
    if ( a.empty() )
    {
        return b;
    }
    if ( b.empty() )
    {
        return a;
    }
    const char last = a.back();
    if ( last == '\\' || last == '/' )
    {
        return a + b;
    }
    return a + "\\" + b;
}

std::string Trim( const std::string& value )
{
    const size_t begin = value.find_first_not_of( " \t\r\n" );
    if ( begin == std::string::npos )
    {
        return std::string();
    }
    const size_t end = value.find_last_not_of( " \t\r\n" );
    return value.substr( begin, end - begin + 1 );
}

std::string BaseName( const std::string& path )
{
    const size_t slash = path.find_last_of( "\\/" );
    return slash == std::string::npos ? path : path.substr( slash + 1 );
}

std::string ExtensionLower( const std::string& path )
{
    const size_t dot = path.find_last_of( '.' );
    const size_t slash = path.find_last_of( "\\/" );
    if ( dot == std::string::npos || ( slash != std::string::npos && dot < slash ) )
    {
        return std::string();
    }
    std::string extension = path.substr( dot );
    std::transform( extension.begin(), extension.end(), extension.begin(),
                    []( unsigned char c ) { return static_cast<char>( std::tolower( c ) ); } );
    return extension;
}

bool IsSupportedAttachment( const std::string& path )
{
    const std::string extension = ExtensionLower( path );
    return extension == ".docx" || extension == ".pdf" || extension == ".xlsx"
        || extension == ".xls" || extension == ".txt" || extension == ".md"
        || extension == ".csv" || extension == ".json" || extension == ".log"
        || extension == ".dat" || extension == ".af";
}

std::vector<std::string> SplitComma( const std::string& value )
{
    std::vector<std::string> parts;
    size_t start = 0;
    while ( start <= value.size() )
    {
        const size_t comma = value.find( ',', start );
        const std::string part = Trim( value.substr( start, comma - start ) );
        if ( !part.empty() )
        {
            parts.push_back( part );
        }
        if ( comma == std::string::npos )
        {
            break;
        }
        start = comma + 1;
    }
    return parts;
}

std::string Base64Encode( const std::vector<unsigned char>& data )
{
    static const char table[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    int value = 0;
    int bits = -6;
    for ( unsigned char c : data )
    {
        value = ( value << 8 ) + c;
        bits += 8;
        while ( bits >= 0 )
        {
            out.push_back( table[( value >> bits ) & 0x3F] );
            bits -= 6;
        }
    }
    if ( bits > -6 )
    {
        out.push_back( table[( ( value << 8 ) >> ( bits + 8 ) ) & 0x3F] );
    }
    while ( out.size() % 4 )
    {
        out.push_back( '=' );
    }
    return out;
}

std::vector<unsigned char> Base64Decode( const std::string& input )
{
    static const std::string table =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::vector<unsigned char> out;
    int value = 0;
    int bits = -8;
    for ( unsigned char c : input )
    {
        if ( c == '=' )
        {
            break;
        }
        const size_t pos = table.find( static_cast<char>( c ) );
        if ( pos == std::string::npos )
        {
            continue;
        }
        value = ( value << 6 ) + static_cast<int>( pos );
        bits += 6;
        if ( bits >= 0 )
        {
            out.push_back( static_cast<unsigned char>( ( value >> bits ) & 0xFF ) );
            bits -= 8;
        }
    }
    return out;
}

std::string ProtectSecret( const std::string& plain )
{
    if ( plain.empty() )
    {
        return std::string();
    }
    DATA_BLOB input;
    input.pbData = reinterpret_cast<BYTE*>( const_cast<char*>( plain.data() ) );
    input.cbData = static_cast<DWORD>( plain.size() );
    DATA_BLOB output;
    std::memset( &output, 0, sizeof( output ) );
    if ( CryptProtectData( &input, L"OpenVSP-R2 AI API Key", nullptr, nullptr, nullptr,
                           CRYPTPROTECT_UI_FORBIDDEN, &output ) )
    {
        std::vector<unsigned char> bytes( output.pbData, output.pbData + output.cbData );
        LocalFree( output.pbData );
        return "dpapi:" + Base64Encode( bytes );
    }
    return std::string();
}

std::string UnprotectSecret( const std::string& stored, bool* out_plaintext_legacy = nullptr )
{
    if ( out_plaintext_legacy )
    {
        *out_plaintext_legacy = false;
    }
    if ( stored.rfind( "dpapi:", 0 ) != 0 )
    {
        if ( out_plaintext_legacy && !stored.empty() )
        {
            *out_plaintext_legacy = true;
        }
        return stored;
    }
    const std::vector<unsigned char> bytes = Base64Decode( stored.substr( 6 ) );
    if ( bytes.empty() )
    {
        return std::string();
    }
    DATA_BLOB input;
    input.pbData = const_cast<BYTE*>( bytes.data() );
    input.cbData = static_cast<DWORD>( bytes.size() );
    DATA_BLOB output;
    std::memset( &output, 0, sizeof( output ) );
    std::string plain;
    if ( CryptUnprotectData( &input, nullptr, nullptr, nullptr, nullptr,
                             CRYPTPROTECT_UI_FORBIDDEN, &output ) )
    {
        plain.assign( reinterpret_cast<char*>( output.pbData ), output.cbData );
        if ( output.pbData && output.cbData > 0 )
        {
            SecureZeroMemory( output.pbData, output.cbData );
        }
        LocalFree( output.pbData );
    }
    return plain;
}

std::string JsonEscape( const std::string& value )
{
    std::string out;
    out.reserve( value.size() + 8 );
    for ( char c : value )
    {
        switch ( c )
        {
        case '"': out += "\\\""; break;
        case '\\': out += "\\\\"; break;
        case '\n': out += "\\n"; break;
        case '\r': out += "\\r"; break;
        case '\t': out += "\\t"; break;
        default:
            if ( static_cast<unsigned char>( c ) < 0x20 )
            {
                char buffer[8];
                std::snprintf( buffer, sizeof( buffer ), "\\u%04x", c );
                out += buffer;
            }
            else
            {
                out.push_back( c );
            }
            break;
        }
    }
    return out;
}

// 顶层 JSON 对象键查找：跳过嵌套 {...} / [...] 与字符串内部，防止 log_tail / attachments 中的同名键劫持解析
size_t FindTopLevelJsonValuePos( const std::string& json, const std::string& key )
{
    size_t pos = 0;
    while ( pos < json.size() && ( json[pos] == ' ' || json[pos] == '\t' ||
                                   json[pos] == '\r' || json[pos] == '\n' ) )
    {
        ++pos;
    }
    if ( pos >= json.size() || json[pos] != '{' )
    {
        return std::string::npos;
    }
    int depth = 0;
    bool in_str = false;
    bool esc = false;
    for ( size_t i = pos; i < json.size(); ++i )
    {
        const char c = json[i];
        if ( in_str )
        {
            if ( esc )
            {
                esc = false;
            }
            else if ( c == '\\' )
            {
                esc = true;
            }
            else if ( c == '"' )
            {
                in_str = false;
            }
            continue;
        }
        if ( c == '{' || c == '[' )
        {
            ++depth;
            continue;
        }
        if ( c == '}' || c == ']' )
        {
            --depth;
            if ( depth <= 0 )
            {
                break;
            }
            continue;
        }
        if ( c == '"' )
        {
            if ( depth == 1 )
            {
                size_t j = i + 1;
                std::string k;
                bool kesc = false;
                for ( ; j < json.size(); ++j )
                {
                    const char kc = json[j];
                    if ( kesc )
                    {
                        k.push_back( kc );
                        kesc = false;
                    }
                    else if ( kc == '\\' )
                    {
                        kesc = true;
                    }
                    else if ( kc == '"' )
                    {
                        break;
                    }
                    else
                    {
                        k.push_back( kc );
                    }
                }
                if ( j >= json.size() )
                {
                    break;
                }
                size_t after = j + 1;
                while ( after < json.size() &&
                        ( json[after] == ' ' || json[after] == '\t' ||
                          json[after] == '\r' || json[after] == '\n' ) )
                {
                    ++after;
                }
                if ( after < json.size() && json[after] == ':' )
                {
                    ++after;
                    while ( after < json.size() &&
                            ( json[after] == ' ' || json[after] == '\t' ||
                              json[after] == '\r' || json[after] == '\n' ) )
                    {
                        ++after;
                    }
                    if ( k == key )
                    {
                        return after;
                    }
                }
                i = j;
                continue;
            }
            in_str = true;
            esc = false;
        }
    }
    return std::string::npos;
}

bool ParseHex4( const char* p, unsigned int& out )
{
    unsigned int value = 0;
    for ( int i = 0; i < 4; ++i )
    {
        const unsigned char c = static_cast<unsigned char>( p[i] );
        unsigned int digit = 0;
        if ( c >= '0' && c <= '9' ) digit = c - '0';
        else if ( c >= 'a' && c <= 'f' ) digit = 10 + ( c - 'a' );
        else if ( c >= 'A' && c <= 'F' ) digit = 10 + ( c - 'A' );
        else return false;
        value = ( value << 4 ) | digit;
    }
    out = value;
    return true;
}

void AppendUtf8Codepoint( std::string& out, unsigned int code )
{
    if ( code < 0x80 )
    {
        out.push_back( static_cast<char>( code ) );
    }
    else if ( code < 0x800 )
    {
        out.push_back( static_cast<char>( 0xC0 | ( code >> 6 ) ) );
        out.push_back( static_cast<char>( 0x80 | ( code & 0x3F ) ) );
    }
    else if ( code < 0x10000 )
    {
        out.push_back( static_cast<char>( 0xE0 | ( code >> 12 ) ) );
        out.push_back( static_cast<char>( 0x80 | ( ( code >> 6 ) & 0x3F ) ) );
        out.push_back( static_cast<char>( 0x80 | ( code & 0x3F ) ) );
    }
    else if ( code <= 0x10FFFF )
    {
        out.push_back( static_cast<char>( 0xF0 | ( code >> 18 ) ) );
        out.push_back( static_cast<char>( 0x80 | ( ( code >> 12 ) & 0x3F ) ) );
        out.push_back( static_cast<char>( 0x80 | ( ( code >> 6 ) & 0x3F ) ) );
        out.push_back( static_cast<char>( 0x80 | ( code & 0x3F ) ) );
    }
}

bool ParseJsonStringAt( const std::string& json, size_t& pos, std::string& result )
{
    result.clear();
    if ( pos >= json.size() || json[pos] != '"' )
    {
        return false;
    }
    ++pos;
    bool escaped = false;
    for ( ; pos < json.size(); ++pos )
    {
        const char c = json[pos];
        if ( escaped )
        {
            switch ( c )
            {
            case 'n': result.push_back( '\n' ); break;
            case 'r': result.push_back( '\r' ); break;
            case 't': result.push_back( '\t' ); break;
            case 'b': result.push_back( '\b' ); break;
            case 'f': result.push_back( '\f' ); break;
            case '"': result.push_back( '"' ); break;
            case '\\': result.push_back( '\\' ); break;
            case '/': result.push_back( '/' ); break;
            case 'u':
                if ( pos + 4 < json.size() )
                {
                    unsigned int code = 0;
                    if ( ParseHex4( json.c_str() + pos + 1, code ) )
                    {
                        pos += 4;
                        if ( code >= 0xD800 && code <= 0xDBFF )
                        {
                            // UTF-16 high surrogate: consume matching low surrogate if present.
                            if ( pos + 6 < json.size() && json[pos + 1] == '\\' && json[pos + 2] == 'u' )
                            {
                                unsigned int low = 0;
                                if ( ParseHex4( json.c_str() + pos + 3, low ) && low >= 0xDC00 && low <= 0xDFFF )
                                {
                                    code = 0x10000u + ( ( ( code - 0xD800u ) << 10 ) | ( low - 0xDC00u ) );
                                    pos += 6;
                                }
                                else
                                {
                                    code = 0xFFFDu;
                                }
                            }
                            else
                            {
                                code = 0xFFFDu;
                            }
                        }
                        else if ( code >= 0xDC00 && code <= 0xDFFF )
                        {
                            code = 0xFFFDu;
                        }
                        AppendUtf8Codepoint( result, code );
                    }
                }
                break;
            default: result.push_back( c ); break;
            }
            escaped = false;
        }
        else if ( c == '\\' )
        {
            escaped = true;
        }
        else if ( c == '"' )
        {
            ++pos;
            return true;
        }
        else
        {
            result.push_back( c );
        }
    }
    return false;
}

bool IsJsonDelim( char c )
{
    return c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == ',' || c == '}' || c == ']';
}

std::string ExtractJsonString( const std::string& json, const std::string& key )
{
    size_t pos = FindTopLevelJsonValuePos( json, key );
    if ( pos == std::string::npos || pos >= json.size() || json[pos] != '"' )
    {
        return std::string();
    }
    std::string result;
    return ParseJsonStringAt( json, pos, result ) ? result : std::string();
}

std::string ExtractJsonBool( const std::string& json, const std::string& key )
{
    size_t pos = FindTopLevelJsonValuePos( json, key );
    if ( pos == std::string::npos )
    {
        return std::string();
    }
    if ( json.compare( pos, 4, "true" ) == 0 && ( pos + 4 >= json.size() || IsJsonDelim( json[pos + 4] ) ) )
    {
        return "true";
    }
    if ( json.compare( pos, 5, "false" ) == 0 && ( pos + 5 >= json.size() || IsJsonDelim( json[pos + 5] ) ) )
    {
        return "false";
    }
    if ( pos < json.size() && json[pos] == '"' )
    {
        return ExtractJsonString( json, key );
    }
    return std::string();
}

std::vector<std::string> ExtractModelIds( const std::string& body )
{
    // Proper structural JSON walk: skips string values and deeply nested objects
    // (e.g. description containing "\"id\":\"x\"" or permission[].id).
    std::vector<std::string> ids;
    struct Frame
    {
        char type;       // '{' or '['
        bool expect_key; // meaningful when type == '{'
        bool next_is_id; // true right after reading key "id" and ':'
    };
    std::vector<Frame> stack;
    size_t pos = 0;
    while ( pos < body.size() )
    {
        const char c = body[pos];
        if ( c == ' ' || c == '\t' || c == '\r' || c == '\n' )
        {
            ++pos;
            continue;
        }
        if ( c == '{' )
        {
            if ( !stack.empty() && stack.back().type == '{' ) stack.back().next_is_id = false;
            stack.push_back( { '{', true, false } );
            ++pos;
            continue;
        }
        if ( c == '[' )
        {
            if ( !stack.empty() && stack.back().type == '{' ) stack.back().next_is_id = false;
            stack.push_back( { '[', false, false } );
            ++pos;
            continue;
        }
        if ( c == '}' || c == ']' )
        {
            if ( !stack.empty() ) stack.pop_back();
            ++pos;
            continue;
        }
        if ( c == ',' )
        {
            if ( !stack.empty() && stack.back().type == '{' )
            {
                stack.back().expect_key = true;
                stack.back().next_is_id = false;
            }
            ++pos;
            continue;
        }
        if ( c == ':' )
        {
            if ( !stack.empty() && stack.back().type == '{' )
            {
                stack.back().expect_key = false;
            }
            ++pos;
            continue;
        }
        if ( c == '"' )
        {
            std::string str;
            if ( !ParseJsonStringAt( body, pos, str ) )
            {
                break;
            }
            if ( !stack.empty() && stack.back().type == '{' )
            {
                if ( stack.back().expect_key )
                {
                    // Accept "id" only on top-level model objects inside [ { "id": ... } ]
                    // or { "data": [ { "id": ... } ] } / { "models": [ { "id": ... } ] }.
                    const bool is_model_obj =
                        ( stack.size() == 2 && stack[0].type == '[' ) ||
                        ( stack.size() == 3 && stack[0].type == '{' && stack[1].type == '[' );
                    stack.back().next_is_id = ( is_model_obj && str == "id" );
                    stack.back().expect_key = false;
                }
                else if ( stack.back().next_is_id )
                {
                    const std::string id = Trim( str );
                    if ( !id.empty() )
                    {
                        ids.push_back( id );
                    }
                    stack.back().next_is_id = false;
                }
            }
            continue;
        }
        if ( !stack.empty() && stack.back().type == '{' )
        {
            stack.back().next_is_id = false;
        }
        ++pos;
    }
    std::sort( ids.begin(), ids.end() );
    ids.erase( std::unique( ids.begin(), ids.end() ), ids.end() );
    return ids;
}

std::string SettingsPath()
{
    std::string base = GetEnvUtf8( "LOCALAPPDATA" );
    if ( base.empty() )
    {
        base = GetEnvUtf8( "USERPROFILE" );
    }
    if ( base.empty() )
    {
        return std::string();
    }
    const std::string dir = JoinPath( base, "OpenVSP-R2" );
    EnsureDirectory( dir );
    return JoinPath( dir, "ai_ui.cfg" );
}

std::string DocumentsDir()
{
    std::string base = GetEnvUtf8( "USERPROFILE" );
    if ( base.empty() )
    {
        base = GetEnvUtf8( "LOCALAPPDATA" );
    }
    return JoinPath( base, "Documents" );
}

bool RunProviderRpc( const std::string& python, const std::string& agent,
                     const std::string& ai_dir, std::string& request_json,
                     DWORD timeout_ms, std::string& response_body, std::string& error,
                     const std::atomic<bool>* cancel_flag = nullptr )
{
    response_body.clear();
    error.clear();
    if ( python.empty() || !FileExists( python ) )
    {
        WipeString( request_json );
        error = "未找到可用的内置 Python 运行时（ai\\python\\python.exe）。";
        return false;
    }
    if ( agent.empty() || !FileExists( agent ) )
    {
        WipeString( request_json );
        error = "未找到 AI 后端脚本（ai\\ai_design_agent.py）。";
        return false;
    }
    const std::string command = "\"" + python + "\" \"" + agent + "\" --provider-rpc";
    CaptureResult captured = RunCapture( python, command, ai_dir, timeout_ms, request_json, cancel_flag );
    WipeString( request_json );
    if ( !captured.started )
    {
        error = "无法启动 Python 网络代理子进程：" + captured.error;
        return false;
    }
    if ( captured.canceled )
    {
        error = "请求已取消。";
        return false;
    }
    if ( captured.timed_out )
    {
        error = "请求超时，请检查网络连接、代理或服务商地址。";
        return false;
    }
    response_body = Trim( captured.output );
    if ( ExtractJsonBool( response_body, "ok" ) == "true" )
    {
        return true;
    }
    error = ExtractJsonString( response_body, "error" );
    if ( error.empty() )
    {
        error = response_body.empty()
                    ? ( "请求失败（退出码 " + std::to_string( captured.exit_code ) + "）。" )
                    : response_body.substr( 0, 300 );
    }
    return false;
}

std::function<bool( const std::string& )> g_ImportModelHandler;

std::string FindNewestVsp3( const std::string& directory )
{
    if ( directory.empty() )
    {
        return std::string();
    }
    WIN32_FIND_DATAW data;
    const std::wstring pattern = Widen( directory + "\\*.vsp3" );
    HANDLE find = FindFirstFileW( pattern.c_str(), &data );
    if ( find == INVALID_HANDLE_VALUE )
    {
        return std::string();
    }
    std::string best;
    ULONGLONG best_time = 0;
    do
    {
        if ( data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY )
        {
            continue;
        }
        std::wstring full = Widen( directory + "\\" ) + data.cFileName;
        const std::string path = Narrow( full );
        ULONGLONG stamp = ( static_cast<ULONGLONG>( data.ftLastWriteTime.dwHighDateTime ) << 32 )
                          | data.ftLastWriteTime.dwLowDateTime;
        if ( stamp >= best_time )
        {
            best_time = stamp;
            best = path;
        }
    }
    while ( FindNextFileW( find, &data ) );
    FindClose( find );
    return best;
}

struct LogMessage
{
    std::string text;
};

struct VerifyMessage
{
    uint64_t gen = 0;
    int provider_index = 0;
    bool ok = false;
    std::string text;
};

struct FetchModelsMessage
{
    uint64_t gen = 0;
    int provider_index = 0;
    bool ok = false;
    std::vector<std::string> ids;
    std::string error;
    std::string body_preview;
};

struct StatusMessage
{
    std::string text;
    bool error;
};

struct FinishedMessage
{
    int code;
};

// ---------------------------------------------------------------------------
// MCP 调用提示词弹窗（只保留可复制给 Agent / Harness 的提示词）
// ---------------------------------------------------------------------------
Fl_Window* g_MCPWindow = nullptr;
Fl_Text_Buffer* g_MCPBuffer = nullptr;
Fl_Text_Display* g_MCPDisplay = nullptr;
std::string g_MCPText;

std::string FullPathOf( const std::string& path )
{
    const std::wstring wide = Widen( path );
    if ( wide.empty() )
    {
        return path;
    }
    std::vector<wchar_t> buffer( 32768, L'\0' );
    const DWORD n = GetFullPathNameW( wide.c_str(), static_cast<DWORD>( buffer.size() ), buffer.data(), nullptr );
    if ( n == 0 || n >= buffer.size() )
    {
        return path;
    }
    return Narrow( std::wstring( buffer.data(), n ) );
}

std::string ReadInstallContext( const std::string& mcp_dir )
{
    const std::string file = JoinPath( mcp_dir, "install_context.ini" );
    std::ifstream in( Widen( file ), std::ios::binary );
    if ( !in )
    {
        return std::string();
    }
    std::string text;
    std::string line;
    bool first_line = true;
    while ( std::getline( in, line ) )
    {
        if ( !line.empty() && line.back() == '\r' )
        {
            line.pop_back();
        }
        if ( first_line && line.size() >= 3 &&
             static_cast<unsigned char>( line[0] ) == 0xEF &&
             static_cast<unsigned char>( line[1] ) == 0xBB &&
             static_cast<unsigned char>( line[2] ) == 0xBF )
        {
            line.erase( 0, 3 );
        }
        first_line = false;
        std::size_t begin = line.find_first_not_of( " \t" );
        if ( begin == std::string::npos )
        {
            continue;
        }
        std::size_t end = line.find_last_not_of( " \t" );
        line = line.substr( begin, end - begin + 1 );
        if ( line.empty() || line[0] == '#' || line[0] == ';' )
        {
            continue;
        }
        if ( line.rfind( "PYTHON=", 0 ) == 0 )
        {
            const std::string value = Trim( line.substr( std::strlen( "PYTHON=" ) ) );
            if ( !IsUsablePythonPath( value ) )
            {
                text += "# 提示：安装器记录的 Python 路径不可用（可能是 Microsoft Store 别名），请按下方步骤重新解析\n";
                continue;
            }
        }
        text += line;
        text += '\n';
    }
    return text;
}

void MCPCopyCB( Fl_Widget*, void* )
{
    if ( g_MCPBuffer )
    {
        char* txt = g_MCPBuffer->text();
        if ( txt )
        {
            Fl::copy( txt, g_MCPBuffer->length(), 1 );
            std::free( txt );
        }
    }
}

void MCPCloseCB( Fl_Widget* w, void* )
{
    if ( w && w->window() )
    {
        w->window()->hide();
    }
}

void MCPRefreshWindow()
{
    if ( g_MCPBuffer )
    {
        g_MCPBuffer->text( g_MCPText.c_str() );
    }
}

}  // namespace

void AIDesignWindow::MCPTutorialCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->ShowMCPTutorial();
    }
}

void AIDesignWindow::ShowMCPTutorial()
{
    // 提示词主体保持可移植；安装程序写入的本机路径作为可选加速信息。
    const std::string ai_dir = FullPathOf( ResolveAIDir() );
    const std::string mcp_dir = ai_dir.empty() ? std::string() : FullPathOf( JoinPath( ai_dir, "..\\mcp" ) );
    const std::string install_context = mcp_dir.empty() ? std::string() : ReadInstallContext( mcp_dir );
    const char* portable_prompt = R"OVSP_PROMPT(你是 OpenVSP 飞行器设计代理。请使用目标电脑上安装的 OpenVSP AI V3.1 MCP 服务器完成设计、分析和报告任务。

【0. 重要：路径可移植】
本提示词不绑定任何一台电脑的绝对路径。请先在本机解析下面两个变量，不要照抄示例路径：
  APP_ROOT = OpenVSP AI V3.1 安装目录（目录内应有 vsp.exe、ai\、mcp\）
  PYTHON   = 本机 Python 3.13 解释器（优先 APP_ROOT\ai\python\python.exe，其次 APP_ROOT\.venv\Scripts\python.exe）

【1. 定位 APP_ROOT】
1. 优先读取环境变量 OPENVSP_V31_ROOT、OPENVSP_R3_ROOT、OPENVSP_R2_ROOT 或 OPENVSP_ROOT；
2. 如果 OpenVSP AI V3.1 正在运行，可直接从进程取得 vsp.exe 路径：
     Get-Process vsp -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Path
   把 vsp.exe 所在目录设为 APP_ROOT；
3. 如果软件未运行，检查开始菜单快捷方式：
     Get-ChildItem "$env:APPDATA\Microsoft\Windows\Start Menu\Programs", "$env:ProgramData\Microsoft\Windows\Start Menu\Programs" -Filter "*OpenVSP*.lnk" -Recurse -ErrorAction SilentlyContinue
   通过快捷方式属性解析 TargetPath，把 vsp.exe 所在目录设为 APP_ROOT；
4. 也可以浅层检查常见安装位置（不要递归遍历整个磁盘）：
     Get-ChildItem "$env:LOCALAPPDATA\Programs", "$env:USERPROFILE\Desktop", "$env:USERPROFILE\Downloads", "$env:ProgramFiles", "D:\" -Directory -Filter "OpenVSP*" -ErrorAction SilentlyContinue
5. 找到候选目录后必须确认存在：
     APP_ROOT\vsp.exe
     APP_ROOT\ai\ai_design_agent.py
     APP_ROOT\mcp\openvsp_mcp_server.py
6. 如果仍找不到，向用户询问安装目录；不要遍历全盘，也不要把示例路径当成真实路径。
7. 确认 APP_ROOT 后，把 OPENVSP_ROOT 设置为 APP_ROOT。

【2. 检查 Python 和依赖】
优先使用 APP_ROOT\ai\python\python.exe（安装包内置，已预装全部依赖且不含 pip），其次 APP_ROOT\.venv\Scripts\python.exe，最后使用系统 Python 3.13。
先检查依赖是否已可用（内置 Python 通常直接通过，无需运行 pip）：
  & $PYTHON -c "import sys, numpy, docx, matplotlib, pypdf, openpyxl, PIL, defusedxml; print(sys.version)"
若回退到缺少依赖的系统 Python，再使用系统 Python 安装（不要对无 pip 的内置 Python 运行 -m pip install）：
  & $PYTHON -m pip install -r "$APP_ROOT\ai\requirements.txt"
若目标电脑没有 Python，先向用户说明并安装官方 Python（勾选 Add to PATH），不要假设已有依赖。
如果依赖安装失败，报告缺少的包，不要修改系统 Python 或删除用户环境。

【3. 注册 MCP 服务器】
在 APP_ROOT 下执行（安装器会自动探测本机路径，不要手写其他电脑的路径）：
  & $PYTHON "$APP_ROOT\mcp\install_mcp.py" --install --target all
若当前 Agent/Harness 不支持自动安装，请使用以下 stdio 配置，并把变量解析成本机实际值：
  command: $PYTHON
  args: ["$APP_ROOT\mcp\openvsp_mcp_server.py"]
  env:
    OPENVSP_ROOT=$APP_ROOT
    OPENVSP_PYTHONPATH=$APP_ROOT\python
写配置前先向用户说明会修改本机 Agent/MCP 配置文件；重启或重载 Agent 后，确认 MCP tools/list 中出现 openvsp_* 工具。

【4. 设计任务要求】
1. 通过 MCP 工具建立或读取 OpenVSP 模型；
2. 运行 VSPAERO 气动与稳定性分析；
3. 检查俯仰和航向静稳定性；若不稳定，按布局调整参数并复算，最多 3 轮；
4. 使用最终模型和实际运行数据生成 Word 报告；
5. 明确区分任务完成、工程可行、证据完整和推荐状态；不得伪造 pass 或把概念分析称为已验证可行。

【5. 可用工具】
以目标电脑 MCP tools/list 为准，主要包括：
  openvsp_status, openvsp_new_model, openvsp_build_aircraft,
  openvsp_get_geometry, openvsp_run_vspaero, openvsp_export,
  openvsp_generate_report, openvsp_list_files。

【6. 安装前检查】
- 不要从本提示词复制任何本机绝对路径；所有路径必须先在本机解析；
- 不要上传 API Key、用户附件或本机配置文件；
- 如 MCP 工具未出现，先检查 Python、OPENVSP_ROOT 和 server 路径，不要退化为伪造数据。
)OVSP_PROMPT";

    std::ostringstream prompt;
    if ( !install_context.empty() )
    {
        prompt << "【本机安装信息（由安装程序写入，供本机 Agent 优先使用）】\n"
               << install_context
               << "说明：如果目标电脑不是这台电脑，或上述路径不存在，请忽略本机路径，"
               << "按下面的【1. 定位 APP_ROOT】重新解析。\n\n";
    }
    prompt << portable_prompt;
    g_MCPText = prompt.str();

    if ( !g_MCPWindow )
    {
        Fl_Window* win = new Fl_Window( 920, 670, "OpenVSP AI V3.1 MCP 调用提示词" );
        win->begin();
        Fl_Box* title = new Fl_Box( 15, 8, 890, 28,
            "MCP 调用提示词 — 可复制到其他电脑的 Agent / Harness" );
        title->labelfont( FL_BOLD );
        title->labelsize( 14 );
        g_MCPBuffer = new Fl_Text_Buffer();
        g_MCPDisplay = new Fl_Text_Display( 15, 44, 890, 550 );
        g_MCPDisplay->buffer( g_MCPBuffer );
        g_MCPDisplay->wrap_mode( Fl_Text_Display::WRAP_AT_BOUNDS, 0 );
        Fl_Button* copy_btn = new Fl_Button( 15, 610, 190, 32, "复制提示词" );
        copy_btn->callback( MCPCopyCB, nullptr );
        copy_btn->tooltip( "复制整段可移植提示词，粘贴到其他电脑的 Agent / Harness" );
        Fl_Button* close_btn = new Fl_Button( 805, 610, 100, 32, "关闭" );
        close_btn->callback( MCPCloseCB, nullptr );
        win->end();
        win->set_modal();
        g_MCPWindow = win;
    }
    MCPRefreshWindow();
    g_MCPWindow->show();
    if ( g_MCPDisplay )
    {
        g_MCPDisplay->scroll( 0, 0 );
    }
    g_MCPWindow->redraw();
}

void AIDesignWindow::SetImportModelHandler( std::function<bool( const std::string& )> handler )
{
    g_ImportModelHandler = std::move( handler );
}

AIDesignWindow* AIDesignWindow::GetInstance()
{
    if ( !g_AIDesignWindow )
    {
        g_AIDesignWindow = new AIDesignWindow();
    }
    return g_AIDesignWindow;
}

namespace
{
struct DomainPreset
{
    const char* id;
    const char* label;
    const char* prompt_hint;
    const char* example_prompt;
};

const DomainPreset kDomainPresets[] = {
    {
        "auto",
        "自动识别（整机 · 螺旋桨 · 翼型）",
        "设计需求（自然语言：支持整机飞行器、螺旋桨正向/反推、翼型 XFOIL 分析/修型/PARSEC 优化）:",
        "设计一架常规布局电动长航时无人机，最大起飞重量 25 kg，海拔 1000 m，"
        "巡航速度 25 m/s，失速速度不超过 13.5 m/s，有效载荷 5 kg；"
        "翼展不超过 4.8 m，展弦比不小于 9；采用常规尾翼（水平尾翼 + 垂直尾翼）"
        "和电动动力，翼型根据巡航工况从翼型库自动选择。请生成 OpenVSP 模型，"
        "完成 VSPAERO 气动计算、CLmax、巡航升阻比、静稳定裕度、功率需求与续航估算，"
        "并生成设计报告。"
    },
    {
        "aircraft",
        "整机飞行器（常规 · V尾 · 飞翼 · 鸭翼 · 串列翼）",
        "整机设计需求（重量、海拔、巡航/失速速度、五类布局、动力、静稳定裕度、翼型/尾翼等）:",
        "设计一架常规布局电动长航时无人机，最大起飞重量 25 kg，海拔 1000 m，"
        "巡航速度 25 m/s，失速速度不超过 13.5 m/s，有效载荷 5 kg；"
        "翼展不超过 4.8 m，展弦比不小于 9；采用常规尾翼（水平尾翼 + 垂直尾翼）"
        "和电动动力，翼型根据巡航工况从翼型库自动选择。请生成 OpenVSP 模型，"
        "完成 VSPAERO 气动计算、CLmax、巡航升阻比、静稳定裕度、功率需求与续航估算，"
        "并生成设计报告。"
    },
    {
        "propeller",
        "螺旋桨设计（电动 · 油动 · 直升机 · 单桨与共轴）",
        "螺旋桨设计需求（直径/叶数/桨距/转速/海拔/前飞速度，或目标推力/功率上限反推、共轴双桨、翼型等）:",
        "设计一个电动螺旋桨，目标推力 15 N，直径 0.4 m，3 叶，转速 4000 rpm，海拔 500 m，"
        "采用 NACA 4412 翼型；自动反推几何桨距，完成 OpenVSP PROP 建模、"
        "VSPAERO 非定常旋翼气动计算与 BEMT 校核，并生成螺旋桨设计报告。"
    },
    {
        "airfoil",
        "翼型设计（1647 UIUC库 · XFOIL 6.99 · 修型与襟翼）",
        "翼型设计需求（指定 UIUC/NACA 翼型或上传 .dat、雷诺数 Re、迎角、弯度/厚度/前后缘襟翼修型或 PARSEC 优化）:",
        "基于 Clark Y 翼型，在雷诺数 50 万、设计迎角 4 度工况下执行 XFOIL 气动分析与 "
        "PARSEC-10 遗传算法优化（兼顾高升阻比与低俯仰力矩，相对厚度保持约 12%），"
        "导出 .dat 翼型坐标、OpenVSP 预览模型与设计报告。"
    },
};
const int kDomainPresetCount = static_cast<int>( sizeof( kDomainPresets ) / sizeof( kDomainPresets[0] ) );

const char* const kLegacyExamplePrompts[] = {
    "设计一架常规布局电动长航时无人机，最大起飞重量 25 kg，海拔 1000 m，"
    "巡航速度 25 m/s，失速速度不超过 12 m/s，有效载荷 5 kg；"
    "翼展不超过 4.5 m，展弦比不小于 9；采用常规尾翼（水平尾翼 + 垂直尾翼）"
    "和电动动力，翼型根据巡航工况从翼型库自动选择。请生成 OpenVSP 模型，"
    "完成 VSPAERO 气动计算、CLmax、巡航升阻比、静稳定裕度、功率需求与续航估算，"
    "并生成设计报告。",
};

bool IsBuiltInExamplePrompt( const std::string& text )
{
    const std::string t = Trim( text );
    if ( t.empty() )
    {
        return true;
    }
    for ( int i = 0; i < kDomainPresetCount; ++i )
    {
        if ( t == Trim( kDomainPresets[i].example_prompt ) )
        {
            return true;
        }
    }
    for ( const char* legacy : kLegacyExamplePrompts )
    {
        if ( t == Trim( legacy ) )
        {
            return true;
        }
    }
    return false;
}
} // namespace

void AIDesignWindow::ShowWindow( const std::string& domain )
{
    AIDesignWindow* window = GetInstance();
    if ( !domain.empty() )
    {
        window->SetDomain( domain, true );
    }
    window->show();
    window->Fl_Double_Window::redraw();
}

bool AIDesignWindow::IsForwardTabActive() const
{
    return m_MainTabs && m_ForwardTabGroup && ( m_MainTabs->value() == m_ForwardTabGroup );
}

bool AIDesignWindow::IsDynamicsTabActive() const
{
    return m_MainTabs && m_DynamicsTabGroup && ( m_MainTabs->value() == m_DynamicsTabGroup );
}

void AIDesignWindow::SyncDynamicsTabBounds()
{
    if ( !m_MainTabs || !m_DynamicsTabGroup )
    {
        return;
    }
    const Fl_Widget* ref = m_ForwardTabGroup ? static_cast<const Fl_Widget*>( m_ForwardTabGroup )
                                             : static_cast<const Fl_Widget*>( m_AITabGroup );
    if ( !ref )
    {
        return;
    }
    const int rx = ref->x();
    const int ry = ref->y();
    const int rw = ref->w();
    const int rh = ref->h();
    if ( rw <= 0 || rh <= 0 )
    {
        return;
    }
    const bool group_mismatch =
        ( m_DynamicsTabGroup->x() != rx || m_DynamicsTabGroup->y() != ry ||
          m_DynamicsTabGroup->w() != rw || m_DynamicsTabGroup->h() != rh );
    if ( group_mismatch )
    {
        m_DynamicsTabGroup->resize( rx, ry, rw, rh );
    }
    if ( m_DynamicsPanel )
    {
        const int px = rx + 2;
        const int py = ry + 2;
        const int pw = std::max( 200, rw - 4 );
        const int ph = std::max( 200, rh - 4 );
        if ( m_DynamicsPanel->x() != px || m_DynamicsPanel->y() != py ||
             m_DynamicsPanel->w() != pw || m_DynamicsPanel->h() != ph )
        {
            m_DynamicsPanel->resize( px, py, pw, ph );
        }
    }
    if ( group_mismatch && m_DynamicsTabGroup->parent() == m_MainTabs )
    {
        m_MainTabs->init_sizes();
    }
}

void AIDesignWindow::resize( int X, int Y, int W, int H )
{
    Fl_Double_Window::resize( X, Y, W, H );
    // 动稳定性标签页在螺旋桨/翼型领域会从 Fl_Tabs 暂时移出；窗口缩放或跨屏 DPI 变化时
    // 仍同步更新其几何尺寸，防止切回整机领域后右侧 3D 姿态动画窗与底部读数被裁切遮挡。
    SyncDynamicsTabBounds();
}

void AIDesignWindow::SwitchToTab( const std::string& tab_name )
{
    if ( !m_MainTabs || !m_AITabGroup || !m_ForwardTabGroup )
    {
        return;
    }
    if ( tab_name == "dynamics" && m_DynamicsTabGroup )
    {
        const std::string dom = CurrentDomainId();
        if ( dom == "propeller" || dom == "airfoil" )
        {
            SetDomain( "aircraft", false );
        }
        SyncDynamicsTabBounds();
        if ( m_DynamicsTabGroup->parent() != m_MainTabs )
        {
            m_MainTabs->add( m_DynamicsTabGroup );
        }
        SyncDynamicsTabBounds();
        if ( m_DynamicsPanel && m_ForwardHost )
        {
            m_DynamicsPanel->SyncFromAircraft( m_ForwardHost->GetAircraftSnapshot(), true );
        }
        m_MainTabs->value( m_DynamicsTabGroup );
    }
    else if ( tab_name == "forward" )
    {
        if ( m_DynamicsPanel ) m_DynamicsPanel->StopAnimation();
        if ( m_ForwardHost )
        {
            m_ForwardHost->SetDomain( CurrentDomainId() );
        }
        m_MainTabs->value( m_ForwardTabGroup );
    }
    else
    {
        if ( m_DynamicsPanel ) m_DynamicsPanel->StopAnimation();
        m_MainTabs->value( m_AITabGroup );
    }
    UpdateActionLabelsForTab();
    m_MainTabs->redraw();
}

void AIDesignWindow::UpdateActionLabelsForTab()
{
    const bool fwd = IsForwardTabActive();
    const bool dyn = IsDynamicsTabActive();
    if ( m_StartButton )
    {
        m_StartButton->copy_label( dyn ? "高保真动稳求解" : ( fwd ? "开始正向计算" : "开始设计" ) );
        m_StartButton->tooltip( dyn
            ? "基于当前正向几何参数运行真实 OpenVSP + VSPAERO -stab 高保真动稳定性求解并生成 Word 报告"
            : ( fwd
                ? "按当前正向设计面板参数运行完整 OpenVSP + VSPAERO / XFOIL 求解并生成 Word 设计报告"
                : "按自然语言需求与附件调用 AI / 离线设计流程生成模型与设计报告" ) );
        m_StartButton->redraw();
    }
    if ( m_GAButton )
    {
        m_GAButton->tooltip( fwd
            ? "以当前正向设计参数为精确基线运行遗传算法优化（整机 VSPAERO GA / 螺旋桨 GA / 翼型 PARSEC-10 GA）"
            : "在当前设计领域运行遗传算法优化（整机 VSPAERO GA / 螺旋桨 GA / 翼型 PARSEC-10 XFOIL GA）" );
    }
}

void AIDesignWindow::MainTabCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( !window ) return;
    if ( window->IsDynamicsTabActive() )
    {
        window->SyncDynamicsTabBounds();
        if ( window->m_ForwardHost ) window->m_ForwardHost->StopPropellerSpin();
        if ( window->m_DynamicsPanel && window->m_ForwardHost )
        {
            window->m_DynamicsPanel->SyncFromAircraft( window->m_ForwardHost->GetAircraftSnapshot(), true );
        }
    }
    else
    {
        if ( window->m_DynamicsPanel ) window->m_DynamicsPanel->StopAnimation();
        if ( !window->IsForwardTabActive() && window->m_ForwardHost )
        {
            window->m_ForwardHost->StopPropellerSpin();
        }
        if ( window->IsForwardTabActive() && window->m_ForwardHost )
        {
            window->m_ForwardHost->SetDomain( window->CurrentDomainId() );
        }
    }
    window->UpdateActionLabelsForTab();
}

std::string AIDesignWindow::CurrentDomainId() const
{
    if ( !m_DomainChoice )
    {
        return "auto";
    }
    const int idx = m_DomainChoice->value();
    if ( idx >= 0 && idx < kDomainPresetCount )
    {
        return kDomainPresets[idx].id;
    }
    return "auto";
}

void AIDesignWindow::SetDomain( const std::string& domain, bool fill_example )
{
    int target = 0;
    for ( int i = 0; i < kDomainPresetCount; ++i )
    {
        if ( domain == kDomainPresets[i].id )
        {
            target = i;
            break;
        }
    }
    if ( m_DomainChoice )
    {
        m_DomainChoice->value( target );
    }
    if ( m_PromptLabel )
    {
        m_PromptLabel->copy_label( kDomainPresets[target].prompt_hint );
        m_PromptLabel->redraw();
    }
    if ( fill_example && m_PromptInput )
    {
        const std::string cur = m_PromptInput->value() ? m_PromptInput->value() : "";
        if ( IsBuiltInExamplePrompt( cur ) )
        {
            m_PromptInput->value( kDomainPresets[target].example_prompt );
            m_PromptInput->position( 0 );
        }
    }
    const std::string dom_id = kDomainPresets[target].id;
    if ( m_TitleBox )
    {
        if ( dom_id == "aircraft" )
        {
            m_TitleBox->copy_label( "AI 整机设计工作台（自然语言 AI + 正向设计 + 动稳定性分析）" );
            copy_label( "OpenVSP AI V3.1 · AI 整机设计（自然语言 + 正向设计 + 动稳定性）" );
        }
        else if ( dom_id == "propeller" )
        {
            m_TitleBox->copy_label( "AI 螺旋桨设计工作台（自然语言 AI + 嵌入式参数化正向设计）" );
            copy_label( "OpenVSP AI V3.1 · AI 螺旋桨设计（自然语言 + 正向设计）" );
        }
        else if ( dom_id == "airfoil" )
        {
            m_TitleBox->copy_label( "AI 翼型设计工作台（自然语言 AI + 嵌入式翼型库／修型／XFOIL）" );
            copy_label( "OpenVSP AI V3.1 · AI 翼型设计（自然语言 + 正向设计）" );
        }
        else
        {
            m_TitleBox->copy_label( "OpenVSP AI V3.1 辅助设计工作台（自然语言 AI + 正向设计 + 动稳）" );
            copy_label( "OpenVSP AI V3.1 · AI 整机 / 螺旋桨 / 翼型设计助手" );
        }
        m_TitleBox->redraw();
    }
    if ( m_ForwardTabGroup )
    {
        if ( dom_id == "propeller" ) m_ForwardTabGroup->copy_label( "  螺旋桨正向设计（参数化）  " );
        else if ( dom_id == "airfoil" ) m_ForwardTabGroup->copy_label( "  翼型正向设计（库·修型·XFOIL）  " );
        else m_ForwardTabGroup->copy_label( "  整机正向设计（参数化）  " );
    }
    if ( m_ForwardHost )
    {
        m_ForwardHost->SetDomain( dom_id );
    }
    // 动稳定性与操纵性标签页仅在整机 / 自动识别领域显示，螺旋桨与翼型领域自动隐藏
    if ( m_MainTabs && m_DynamicsTabGroup )
    {
        const bool show_dyn = ( dom_id == "aircraft" || dom_id == "auto" );
        if ( show_dyn )
        {
            SyncDynamicsTabBounds();
            if ( m_DynamicsTabGroup->parent() != m_MainTabs )
            {
                m_MainTabs->add( m_DynamicsTabGroup );
            }
            SyncDynamicsTabBounds();
            if ( m_DynamicsPanel && m_ForwardHost )
            {
                m_DynamicsPanel->SyncFromAircraft( m_ForwardHost->GetAircraftSnapshot(), true );
            }
        }
        else
        {
            if ( m_DynamicsPanel ) m_DynamicsPanel->StopAnimation();
            if ( m_MainTabs->value() == m_DynamicsTabGroup && m_ForwardTabGroup )
            {
                m_MainTabs->value( m_ForwardTabGroup );
            }
            if ( m_DynamicsTabGroup->parent() == m_MainTabs )
            {
                m_MainTabs->remove( m_DynamicsTabGroup );
            }
        }
    }
    if ( m_MainTabs )
    {
        m_MainTabs->redraw();
    }
    UpdateActionLabelsForTab();
}

void AIDesignWindow::DomainCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->SetDomain( window->CurrentDomainId(), true );
    }
}

void AIDesignWindow::FillExampleCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( !window || !window->m_PromptInput )
    {
        return;
    }
    int idx = window->m_DomainChoice ? window->m_DomainChoice->value() : 0;
    if ( idx < 0 || idx >= kDomainPresetCount )
    {
        idx = 0;
    }
    window->m_PromptInput->value( kDomainPresets[idx].example_prompt );
    window->m_PromptInput->position( 0 );
}

AIDesignWindow::AIDesignWindow() : Fl_Double_Window( 1060, 776, "OpenVSP AI V3.1 · AI 整机 / 螺旋桨 / 翼型设计助手" )
{
    BuildWidgets();
    LoadSettings();

    if ( m_ApiKeyInput && m_ApiKeyInput->value() && m_ApiKeyInput->value()[0] )
    {
        SetStatus( "已加载本机保存的 API Key，正在验证...", false );
        StartVerifyKey();
    }

    // Optional preload hook for demos/automation: OPENVSP_AI_ATTACHMENTS uses
    // ';' separated document paths, e.g. Word/PDF/Excel technical documents.
    const std::string preload = GetEnvUtf8( "OPENVSP_AI_ATTACHMENTS" );
    if ( !preload.empty() )
    {
        std::string paths = preload;
        size_t start = 0;
        while ( start <= paths.size() )
        {
            const size_t separator = paths.find( ';', start );
            const std::string path = Trim( paths.substr( start, separator - start ) );
            if ( !path.empty() && FileExists( path ) && IsSupportedAttachment( path ) )
            {
                m_Attachments.push_back( path );
            }
            if ( separator == std::string::npos )
            {
                break;
            }
            start = separator + 1;
        }
        RefreshAttachmentList();
    }

    const std::string prompt_preload = GetEnvUtf8( "OPENVSP_AI_PROMPT" );
    if ( !prompt_preload.empty() && m_PromptInput )
    {
        m_PromptInput->value( prompt_preload.c_str() );
        m_PromptInput->position( 0 );
    }

    const std::string case_preload = GetEnvUtf8( "OPENVSP_AI_CASE_MODEL" );
    if ( !case_preload.empty() && FileExists( case_preload )
         && ExtensionLower( case_preload ) == ".vsp3" )
    {
        m_CasePath = case_preload;
        RefreshCaseList();
    }

    const std::string domain_preload = GetEnvUtf8( "OPENVSP_AI_DOMAIN" );
    if ( !domain_preload.empty() )
    {
        SetDomain( domain_preload, true );
    }
    const std::string tab_preload = GetEnvUtf8( "OPENVSP_AI_TAB" );
    if ( !tab_preload.empty() )
    {
        SwitchToTab( tab_preload );
    }
    const std::string dyn_view_preload = GetEnvUtf8( "OPENVSP_AI_DYN_VIEW" );
    if ( m_DynamicsPanel && dyn_view_preload == "splane" )
    {
        m_DynamicsPanel->SetVisualView( 1 );
    }

    end();
    size_range( 960, 700 );
    resizable( this );
}

void AIDesignWindow::ShutdownWorkers( bool save_config )
{
    if ( m_DynamicsPanel )
    {
        m_DynamicsPanel->StopAnimation();
    }
    if ( m_ForwardHost )
    {
        m_ForwardHost->StopPropellerSpin();
    }
    Fl::remove_timeout( FinishPollCB, this );
    if ( save_config )
    {
        StoreCurrentConfig( false );
        if ( m_ConfigDirty )
        {
            SaveSettings();
        }
    }
    m_StopRequested = true;
    m_CancelRpc = true;
    {
        std::lock_guard<std::mutex> lock( m_ProcessMutex );
        if ( m_JobHandle )
        {
            TerminateJobObject( static_cast<HANDLE>( m_JobHandle ), 1 );
        }
        else if ( m_ProcessHandle )
        {
            TerminateProcess( static_cast<HANDLE>( m_ProcessHandle ), 1 );
        }
    }
    if ( m_ReaderThread.joinable() )
    {
        m_ReaderThread.join();
    }
    if ( m_VerifyThread.joinable() )
    {
        m_VerifyThread.join();
    }
    if ( m_FetchThread.joinable() )
    {
        m_FetchThread.join();
    }
}

void AIDesignWindow::ShutdownIfRunning()
{
    if ( !g_AIDesignWindow )
    {
        return;
    }
    g_AIDesignWindow->ShutdownWorkers( true );
}

AIDesignWindow::~AIDesignWindow()
{
    ShutdownWorkers( true );
    for ( auto& kv : m_ProviderKeys )
    {
        WipeString( kv.second );
    }
    m_ProviderKeys.clear();
    if ( m_LogDisplay )
    {
        m_LogDisplay->buffer( nullptr );
    }
    delete m_LogBuffer;
    m_LogBuffer = nullptr;
    if ( m_DynamicsTabGroup && m_DynamicsTabGroup->parent() == nullptr )
    {
        delete m_DynamicsTabGroup;
        m_DynamicsTabGroup = nullptr;
    }
    g_AIDesignWindow = nullptr;
}

void AIDesignWindow::BuildWidgets()
{
    begin();

    // ---- 顶栏：标题 + 设计领域切换 ----
    m_TitleBox = new Fl_Box( 14, 6, 560, 26,
                             "OpenVSP AI V3.1 辅助设计工作台（自然语言 AI + 嵌入式正向设计）" );
    m_TitleBox->labelfont( FL_HELVETICA_BOLD );
    m_TitleBox->labelsize( 14 );
    m_TitleBox->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    Fl_Box* domain_label = new Fl_Box( 578, 7, 74, 24, "设计领域:" );
    domain_label->align( FL_ALIGN_RIGHT | FL_ALIGN_INSIDE );
    domain_label->labelsize( 12 );
    m_DomainChoice = new Fl_Choice( 656, 7, 390, 24 );
    m_DomainChoice->textsize( 12 );
    for ( int i = 0; i < kDomainPresetCount; ++i )
    {
        m_DomainChoice->add( kDomainPresets[i].label );
    }
    m_DomainChoice->value( 0 );
    m_DomainChoice->callback( DomainCB, this );
    m_DomainChoice->tooltip( "选择整机飞行器、螺旋桨或翼型通道；自然语言 AI 与嵌入式正向设计面板同步切换" );

    // ---- 主工作区标签页：自然语言 AI 设计 + 嵌入式正向设计 ----
    m_MainTabs = new Fl_Tabs( 14, 38, 1032, 446 );
    m_MainTabs->labelsize( 13 );
    m_MainTabs->selection_color( fl_rgb_color( 219, 234, 254 ) );
    m_MainTabs->callback( MainTabCB, this );

    // === 标签页 1：自然语言 AI 设计 ===
    m_AITabGroup = new Fl_Group( 14, 66, 1032, 418, "  自然语言 AI 设计  " );
    m_AITabGroup->labelfont( FL_HELVETICA_BOLD );
    m_AITabGroup->labelsize( 12 );
    {
        // Provider row
        Fl_Box* provider_label = new Fl_Box( 22, 78, 74, 24, "服务商:" );
        provider_label->align( FL_ALIGN_RIGHT | FL_ALIGN_INSIDE );
        m_ProviderChoice = new Fl_Choice( 100, 78, 195, 24 );
        for ( int i = 0; i < kProviderCount; ++i )
        {
            m_ProviderChoice->add( kProviders[i].label );
        }
        m_ProviderChoice->value( 0 );
        m_ProviderChoice->callback( ProviderCB, this );

        Fl_Box* url_label = new Fl_Box( 302, 78, 70, 24, "请求地址:" );
        url_label->align( FL_ALIGN_RIGHT | FL_ALIGN_INSIDE );
        m_BasePresetChoice = new Fl_Choice( 376, 78, 290, 24 );
        m_BasePresetChoice->callback( BasePresetCB, this );
        m_BasePresetChoice->tooltip( "按服务商选择请求地址；最后一项“自定义…”可手动输入" );
        m_BaseUrlInput = new Fl_Input( 672, 78, 362, 24 );
        m_BaseUrlInput->callback( BaseUrlInputCB, this );
        m_BaseUrlInput->tooltip( "实际请求地址（base_url）；选择预设后可继续编辑，最后一项为自定义" );
        UpdateBaseUrlChoices( 0, "" );

        // API key / model row
        Fl_Box* key_label = new Fl_Box( 22, 110, 74, 24, "API Key:" );
        key_label->align( FL_ALIGN_RIGHT | FL_ALIGN_INSIDE );
        m_ApiKeyInput = new Fl_Input( 100, 110, 330, 24 );
        m_ApiKeyInput->type( FL_SECRET_INPUT );

        m_SaveKeyButton = new Fl_Button( 436, 110, 72, 24, "保存" );
        m_SaveKeyButton->callback( SaveKeyCB, this );
        m_SaveKeyButton->tooltip( "将当前 API Key 经 Windows DPAPI 加密保存到本机，"
                                  "并按服务商分别记忆；不会上传到任何第三方" );

        m_FetchButton = new Fl_Button( 514, 110, 112, 24, "获取模型列表" );
        m_FetchButton->callback( FetchCB, this );

        Fl_Box* model_label = new Fl_Box( 630, 110, 40, 24, "模型:" );
        model_label->align( FL_ALIGN_RIGHT | FL_ALIGN_INSIDE );
        m_ModelChoice = new Fl_Input_Choice( 674, 110, 360, 24 );
        m_ModelChoice->callback( ModelCB, this );

        // Prompt
        m_PromptLabel = new Fl_Box( 24, 144, 870, 20, kDomainPresets[0].prompt_hint );
        m_PromptLabel->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        m_FillExampleButton = new Fl_Button( 904, 140, 130, 24, "填入示例需求" );
        m_FillExampleButton->callback( FillExampleCB, this );
        m_FillExampleButton->tooltip( "按当前设计领域填入一条推荐自然语言示例" );

        m_PromptInput = new Fl_Multiline_Input( 24, 168, 1010, 190 );
        m_PromptInput->wrap( 1 );
        m_PromptInput->value( kDomainPresets[0].example_prompt );

        // Upload row: technical documents + custom .dat airfoils
        m_UploadButton = new Fl_Button( 24, 366, 132, 26, "上传文档/翼型…" );
        m_UploadButton->callback( UploadCB, this );
        m_UploadButton->tooltip( "上传 Word/PDF/Excel/TXT 技术资料，或 .dat 翼型坐标文件（供翼型/螺旋桨/整机正向与 AI 共用）" );
        m_AttachmentOutput = new Fl_Output( 162, 366, 720, 26 );
        m_AttachmentOutput->value( "未上传文档（可选：Word/PDF/Excel/TXT 技术资料或 .dat 翼型文件）" );
        m_AttachmentOutput->tooltip( "选中的文档或 .dat 翼型路径；解析由 AI 后端完成" );
        m_ClearAttachmentsButton = new Fl_Button( 888, 366, 146, 26, "清空附件" );
        m_ClearAttachmentsButton->callback( ClearCB, this );
        m_ClearAttachmentsButton->deactivate();

        // Uploaded .vsp3 case
        m_UploadCaseButton = new Fl_Button( 24, 398, 132, 26, "上传案例…" );
        m_UploadCaseButton->callback( UploadCaseCB, this );
        m_UploadCaseButton->tooltip( "上传 .vsp3 案例：整机模式下作为修改/优化基线；螺旋桨/翼型模式下支持自动挂载或替换机翼翼型" );
        m_CaseOutput = new Fl_Output( 162, 398, 720, 26 );
        m_CaseOutput->value( "未上传案例（可选：.vsp3；修改基线 / 螺旋桨挂载目标 / 翼型替换目标）" );
        m_CaseOutput->tooltip( "上传的 .vsp3 案例路径" );
        m_ClearCaseButton = new Fl_Button( 888, 398, 146, 26, "清空案例" );
        m_ClearCaseButton->callback( ClearCaseCB, this );
        m_ClearCaseButton->deactivate();

        Fl_Box* ai_tip = new Fl_Box( 24, 430, 1010, 44,
            "提示：自然语言模式支持 DeepSeek / GLM / Kimi / GPT 及离线规则推理；如需直接通过参数表单、滑块、翼型库与实时 2D 预览进行参数化建模与计算，"
            "请直接点击上方右侧“正向设计（参数化）”标签页（原生内嵌，无需打开网页）。" );
        ai_tip->labelsize( 11 );
        ai_tip->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE | FL_ALIGN_WRAP );
        ai_tip->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    m_AITabGroup->end();

    // === 标签页 2：嵌入式参数化正向设计（整机 / 螺旋桨 / 翼型三领域原生内嵌） ===
    m_ForwardTabGroup = new Fl_Group( 14, 66, 1032, 418, "  整机正向设计（参数化）  " );
    m_ForwardTabGroup->labelfont( FL_HELVETICA_BOLD );
    m_ForwardTabGroup->labelsize( 12 );
    {
        AIForwardCallbacks cbs;
        cbs.on_quick_model = [this]()
        {
            StartDesign( false, false, true );
        };
        cbs.on_prop_generate_animation = [this]()
        {
            StartDesign( false, false, false, false, true );
        };
        cbs.on_sync_prompt = [this]( const std::string& prompt_text )
        {
            if ( m_PromptInput )
            {
                m_PromptInput->value( prompt_text.c_str() );
                m_PromptInput->position( 0 );
            }
            SwitchToTab( "ai" );
            SetStatus( "已将当前正向设计参数同步为自然语言需求，可直接运行 AI 深入优化。", false );
        };
        cbs.on_status = [this]( const std::string& msg, bool err )
        {
            SetStatus( msg, err );
        };
        cbs.resolve_ai_dir = [this]()
        {
            return ResolveAIDir();
        };
        m_ForwardHost = new AIForwardHost( 16, 68, 1028, 414, std::move( cbs ) );
        m_ForwardTabGroup->resizable( m_ForwardHost );
    }
    m_ForwardTabGroup->end();

    // === 标签页 3：嵌入式整机动稳定性与操纵性（原生 FLTK，零网页弹窗） ===
    m_DynamicsTabGroup = new Fl_Group( 14, 66, 1032, 418, "  动稳定性与操纵性  " );
    m_DynamicsTabGroup->labelfont( FL_HELVETICA_BOLD );
    m_DynamicsTabGroup->labelsize( 12 );
    {
        AIForwardCallbacks dcbs;
        dcbs.on_dynamics_hf_solve = [this]()
        {
            StartDesign( false, false, false, true );
        };
        dcbs.on_status = [this]( const std::string& msg, bool err )
        {
            SetStatus( msg, err );
        };
        dcbs.resolve_ai_dir = [this]()
        {
            return ResolveAIDir();
        };
        m_DynamicsPanel = new AircraftDynamicsPanel( 16, 68, 1028, 414, std::move( dcbs ) );
        m_DynamicsTabGroup->resizable( m_DynamicsPanel );
        if ( m_ForwardHost )
        {
            m_DynamicsPanel->SyncFromAircraft( m_ForwardHost->GetAircraftSnapshot(), true );
        }
    }
    m_DynamicsTabGroup->end();

    m_MainTabs->end();
    m_MainTabs->value( m_AITabGroup );

    // ---- 共享底部区域：状态条 + 实时日志 + 统一操作按钮 ----
    m_StatusBox = new Fl_Box( 14, 490, 1032, 22,
                              "就绪。可在“自然语言 AI 设计”与“正向设计（参数化）”之间随时切换；正向设计无需 API Key。" );
    m_StatusBox->box( FL_ENGRAVED_BOX );
    m_StatusBox->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE | FL_ALIGN_CLIP );
    m_StatusBox->labelsize( 11 );
    m_StatusBox->labelcolor( FL_DARK_GREEN );

    Fl_Box* log_label = new Fl_Box( 14, 516, 1032, 18, "运行日志 / 计算与建模过程:" );
    log_label->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
    log_label->labelsize( 12 );

    m_LogBuffer = new Fl_Text_Buffer();
    m_LogDisplay = new Fl_Text_Display( 14, 536, 1032, 148 );
    m_LogDisplay->buffer( m_LogBuffer );
    m_LogDisplay->wrap_mode( Fl_Text_Display::WRAP_AT_BOUNDS, 0 );
    m_LogDisplay->textfont( FL_COURIER );
    m_LogDisplay->textsize( 11 );

    // Action row（略加宽主按钮避免“高保真动稳求解 ↵”与回车箭头重叠）
    m_StartButton = new Fl_Return_Button( 14, 692, 140, 28, "开始设计" );
    m_StartButton->callback( StartCB, this );

    m_GAButton = new Fl_Button( 160, 692, 120, 28, "遗传算法优化" );
    m_GAButton->callback( GACB, this );
    m_GAButton->tooltip( "在当前设计领域运行遗传算法优化（整机 VSPAERO GA / 螺旋桨 GA / 翼型 PARSEC-10 XFOIL GA）" );

    m_ImportModelButton = new Fl_Button( 286, 692, 120, 28, "导入OpenVSP" );
    m_ImportModelButton->callback( ImportModelCB, this );
    m_ImportModelButton->tooltip( "将最近一次生成的整机/螺旋桨/翼型 .vsp3 载入当前 OpenVSP 三维主视图编辑" );
    m_ImportModelButton->deactivate();

    m_StopButton = new Fl_Button( 412, 692, 68, 28, "停止" );
    m_StopButton->callback( StopCB, this );
    m_StopButton->deactivate();

    m_OpenButton = new Fl_Button( 486, 692, 118, 28, "打开设计报告" );
    m_OpenButton->callback( OpenCB, this );
    m_OpenButton->deactivate();

    m_OfflineCheck = new Fl_Check_Button( 612, 692, 94, 28, "离线模式" );
    m_OfflineCheck->tooltip( "自然语言模式下不调用大模型，使用内置规则设计流程（无需 API Key）" );

    m_MCPButton = new Fl_Button( 714, 692, 86, 28, "MCP调用" );
    m_MCPButton->callback( MCPTutorialCB, this );
    m_MCPButton->tooltip( "打开 MCP 调用提示词；复制后粘贴给 Agent / Harness" );

    m_ModifyButton = new Fl_Button( 808, 692, 126, 28, "修改当前设计" );
    m_ModifyButton->callback( ModifyCB, this );
    m_ModifyButton->tooltip( "第一轮设计完成后，在自然语言需求文本框填写修改要求，基于当前 vsp3 继续优化" );
    m_ModifyButton->deactivate();

    m_CloseButton = new Fl_Button( 942, 692, 104, 28, "关闭" );
    m_CloseButton->callback( CloseCB, this );

    Fl_Box* footer = new Fl_Box( 14, 726, 1032, 42,
        "多模式原生内嵌工作台：整机（5类布局 + 滑块 + VSPAERO/GA + 动稳定性五模态/s平面/3D姿态仿真）｜ 螺旋桨（3类桨型/19翼型/共轴/14滑块/GA）｜ "
        "翼型（1647 UIUC库/NACA4/修型与襟翼/XFOIL 6.99/PARSEC-10 GA）。\n"
        "正向设计与动稳定性模块全部原生运行于本窗口及 OpenVSP 主视图内（不弹出网页）；附带 .vsp3 案例时可自动挂载螺旋桨或替换机翼翼型。" );
    footer->labelsize( 10 );
    footer->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE | FL_ALIGN_WRAP );

    ApplyProvider( 0, true );
    UpdateActionLabelsForTab();
    if ( m_PromptInput )
    {
        m_PromptInput->position( 0 );
    }
}

void AIDesignWindow::ProviderCB( Fl_Widget* w, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window && window->m_ProviderChoice )
    {
        window->SwitchProvider( window->m_ProviderChoice->value() );
    }
}

void AIDesignWindow::ApplyProvider( int provider_index, bool reset_base )
{
    if ( provider_index < 0 || provider_index >= kProviderCount )
    {
        provider_index = kProviderCount - 1;
    }
    if ( reset_base )
    {
        UpdateBaseUrlChoices( provider_index, "" );
        m_ModelChoice->clear();
        const std::vector<std::string> models =
            SplitComma( kProviders[provider_index].builtin_models );
        for ( const std::string& model : models )
        {
            AddModelMenuItem( m_ModelChoice, model );
        }
        if ( !models.empty() )
        {
            m_ModelChoice->value( models.front().c_str() );
        }
    }
}

std::string AIDesignWindow::ResolveAIDir() const
{
    const std::string env_dir = GetEnvUtf8( "OPENVSP_AI_DIR" );
    if ( !env_dir.empty() && FileExists( JoinPath( env_dir, "ai_design_agent.py" ) ) )
    {
        return env_dir;
    }

    std::string exe_dir;
    try
    {
        exe_dir = vsp::l10n::ExecutableDirectory().u8string();
    }
    catch ( ... )
    {
        exe_dir.clear();
    }

    std::vector<std::string> candidates;
    if ( !exe_dir.empty() )
    {
        candidates.push_back( JoinPath( exe_dir, "ai" ) );
        candidates.push_back( JoinPath( exe_dir, "..\\ai" ) );
        candidates.push_back( JoinPath( exe_dir, "..\\..\\ai" ) );
        candidates.push_back( JoinPath( exe_dir, "..\\..\\..\\ai" ) );
        candidates.push_back( JoinPath( exe_dir, "..\\..\\..\\..\\ai" ) );
    }
    const std::string r2_root = GetEnvUtf8( "OPENVSP_R2_ROOT" );
    if ( !r2_root.empty() )
    {
        candidates.push_back( JoinPath( r2_root, "ai" ) );
    }

    for ( const std::string& candidate : candidates )
    {
        if ( FileExists( JoinPath( candidate, "ai_design_agent.py" ) ) )
        {
            return candidate;
        }
    }
    if ( !exe_dir.empty() )
    {
        return JoinPath( exe_dir, "ai" );
    }
    return std::string();
}

std::string AIDesignWindow::ResolvePython() const
{
    g_PythonSource.clear();
    g_PythonLastRejected.clear();

    auto consider = []( const std::string& candidate, const std::string& source ) -> bool
    {
        if ( IsUsablePythonPath( candidate ) )
        {
            g_PythonSource = source;
            return true;
        }
        if ( !candidate.empty() && FileExists( candidate ) )
        {
            g_PythonLastRejected = candidate;
        }
        return false;
    };

    // 1) Explicit environment override.
    const std::string env_python = GetEnvUtf8( "OPENVSP_AI_PYTHON" );
    if ( !env_python.empty() && consider( env_python, "env:OPENVSP_AI_PYTHON" ) )
    {
        return env_python;
    }

    // 2) Bundled runtime (ai\python) and per-install venv.
    const std::string ai_dir = ResolveAIDir();
    if ( !ai_dir.empty() )
    {
        const std::string bundled = JoinPath( JoinPath( ai_dir, "python" ), "python.exe" );
        if ( consider( bundled, "bundled:ai\\python" ) )
        {
            return bundled;
        }
        const std::string venv = JoinPath( JoinPath( ai_dir, ".venv\\Scripts" ), "python.exe" );
        if ( consider( venv, "venv:ai\\.venv" ) )
        {
            return venv;
        }
    }

    // 3) Known 3.13 installations FIRST, then PATH entries matching 3.13,
    //    then remaining non-3.12 PATH entries, and only fall back to 3.12
    //    last so the probe can report a precise version mismatch error.
    std::vector<std::string> known_313;
    std::vector<std::string> known_312;
    const std::string local = GetEnvUtf8( "LOCALAPPDATA" );
    const std::string program_files = GetEnvUtf8( "ProgramFiles" );
    const std::string program_files_x86 = GetEnvUtf8( "ProgramFiles(x86)" );
    if ( !local.empty() )
    {
        known_313.push_back( JoinPath( local, "Programs\\Python\\Python313\\python.exe" ) );
        known_312.push_back( JoinPath( local, "Programs\\Python\\Python312\\python.exe" ) );
    }
    if ( !program_files.empty() )
    {
        known_313.push_back( JoinPath( program_files, "Python313\\python.exe" ) );
        known_312.push_back( JoinPath( program_files, "Python312\\python.exe" ) );
    }
    if ( !program_files_x86.empty() )
    {
        known_313.push_back( JoinPath( program_files_x86, "Python313\\python.exe" ) );
    }
    known_313.push_back( "C:\\Python313\\python.exe" );
    for ( const std::string& p : known_313 )
    {
        if ( consider( p, "known:313" ) )
        {
            return p;
        }
    }

    // 4) Scan PATH manually. SearchPathW returns the first name match without
    //    validating it, so it happily accepted the Store alias and returned 9009.
    //    Prefer paths that look like Python 3.13 over generic/3.12 entries.
    std::vector<std::string> path_313;
    std::vector<std::string> path_other;
    std::vector<std::string> path_312;
    const std::string path_env = GetEnvUtf8( "PATH" );
    size_t begin = 0;
    while ( begin <= path_env.size() )
    {
        size_t end_pos = path_env.find( ';', begin );
        std::string directory = path_env.substr( begin, end_pos == std::string::npos
            ? std::string::npos : end_pos - begin );
        if ( !directory.empty() )
        {
            if ( directory.size() >= 2 && directory.front() == '"' && directory.back() == '"' )
            {
                directory = directory.substr( 1, directory.size() - 2 );
            }
            const std::string low_dir = NormalizePathForCompare( directory );
            auto& bucket = ( low_dir.find( "313" ) != std::string::npos || low_dir.find( "3.13" ) != std::string::npos )
                ? path_313
                : ( ( low_dir.find( "312" ) != std::string::npos || low_dir.find( "3.12" ) != std::string::npos )
                    ? path_312 : path_other );
            bucket.push_back( JoinPath( directory, "python.exe" ) );
            bucket.push_back( JoinPath( directory, "python3.exe" ) );
        }
        if ( end_pos == std::string::npos )
        {
            break;
        }
        begin = end_pos + 1;
    }
    for ( const std::string& p : path_313 )
    {
        if ( consider( p, "path:313" ) )
        {
            return p;
        }
    }
    for ( const std::string& p : path_other )
    {
        if ( consider( p, "path" ) )
        {
            return p;
        }
    }
    for ( const std::string& p : known_312 )
    {
        if ( consider( p, "known:312" ) )
        {
            return p;
        }
    }
    for ( const std::string& p : path_312 )
    {
        if ( consider( p, "path:312" ) )
        {
            return p;
        }
    }
    return std::string();
}

std::string AIDesignWindow::ResolveAgentScript() const
{
    const std::string ai_dir = ResolveAIDir();
    if ( ai_dir.empty() )
    {
        return std::string();
    }
    return JoinPath( ai_dir, "ai_design_agent.py" );
}

std::string AIDesignWindow::MakeOutputDir() const
{
    SYSTEMTIME st;
    GetLocalTime( &st );
    static std::atomic<unsigned int> s_dir_seq{ 0 };
    const unsigned int seq = ++s_dir_seq;
    char stamp[96];
    std::snprintf( stamp, sizeof( stamp ), "%04d%02d%02d-%02d%02d%02d-%03d-%u",
                   st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond,
                   static_cast<int>( st.wMilliseconds ), seq );
    const std::string root = JoinPath( DocumentsDir(), "OpenVSP-R2\\designs" );
    const std::string dir = JoinPath( root, stamp );
    EnsureDirectory( dir );
    return dir;
}

int AIDesignWindow::SafeProviderIndex() const
{
    int idx = m_ProviderChoice ? m_ProviderChoice->value() : 0;
    if ( idx < 0 || idx >= kProviderCount )
    {
        idx = 0;
    }
    return idx;
}

std::string AIDesignWindow::BuildConfigJson( const std::string& output_dir, bool ga_mode,
                                             bool modify_mode, bool forward_mode,
                                             bool quick_model_only,
                                             bool dynamics_mode,
                                             bool prop_anim_mode ) const
{
    const int provider_index = SafeProviderIndex();
    const ProviderPreset& preset = kProviders[provider_index];
    std::string base_url = Trim( m_BaseUrlInput->value() ? m_BaseUrlInput->value() : "" );
    while ( !base_url.empty() && base_url.back() == '/' )
    {
        base_url.pop_back();
    }
    const std::string model = Trim( m_ModelChoice->value() ? m_ModelChoice->value() : "" );
    std::string prompt = m_PromptInput->value() ? m_PromptInput->value() : "";
    std::string domain = CurrentDomainId();
    const bool dyn_ga_baseline = ga_mode && IsDynamicsTabActive();
    if ( dynamics_mode )
    {
        domain = "aircraft";
        prompt = "整机飞行器高保真动稳定性与操纵性分析（OpenVSP + VSPAERO -stab）";
    }
    else if ( prop_anim_mode )
    {
        domain = "propeller";
        prompt = "螺旋桨三维旋转与 BEMT 螺旋尾迹动画生成";
    }
    else if ( dyn_ga_baseline && m_ForwardHost )
    {
        domain = "aircraft";
        prompt = "基于当前动稳定性与整机正向几何参数运行遗传算法优化（VSPAERO GA）";
    }
    else if ( forward_mode && m_ForwardHost )
    {
        domain = m_ForwardHost->ActiveForwardDomain();
        prompt = m_ForwardHost->BuildNaturalLanguageSummary();
    }
    else if ( Trim( prompt ).size() < 5 && ( !m_Attachments.empty() || !m_CasePath.empty() ) )
    {
        prompt = "请根据上传的技术文档与 .vsp3 案例，提取技术参数、设计输入与设备选型，"
                 "完成飞行器总体设计、修改或优化，并进行气动分析。";
    }
    const std::string ai_dir = ResolveAIDir();
    const std::string template_path = JoinPath( JoinPath( ai_dir, "templates" ),
                                                "design_report_template.docx" );

    const char* task_str = dynamics_mode ? "dynamics"
                         : ( ga_mode ? "ga"
                         : ( modify_mode ? "modify"
                         : ( ( forward_mode || prop_anim_mode ) ? "forward" : "design" ) ) );

    std::ostringstream stream;
    stream << "{\n";
    stream << "  \"task\": \"" << task_str << "\",\n";
    stream << "  \"domain\": \"" << JsonEscape( domain ) << "\",\n";
    if ( ( dynamics_mode || dyn_ga_baseline ) && m_ForwardHost )
    {
        stream << "  \"forward_params\": " << m_ForwardHost->BuildAircraftForwardParamsJson( false ) << ",\n";
        if ( m_DynamicsPanel )
        {
            stream << "  \"dynamics_params\": " << m_DynamicsPanel->BuildDynamicsParamsJson() << ",\n";
        }
    }
    else if ( ( forward_mode || prop_anim_mode ) && m_ForwardHost )
    {
        stream << "  \"forward_params\": " << m_ForwardHost->BuildForwardParamsJson( quick_model_only, prop_anim_mode ) << ",\n";
        if ( m_DynamicsPanel && domain == "aircraft" )
        {
            stream << "  \"dynamics_params\": " << m_DynamicsPanel->BuildDynamicsParamsJson() << ",\n";
        }
    }
    if ( modify_mode )
    {
        stream << "  \"modify\": true,\n";
        stream << "  \"parent_model\": \"" << JsonEscape( m_LastModelPath ) << "\",\n";
        if ( !m_LastResultPath.empty() ) {
            stream << "  \"parent_result\": \"" << JsonEscape( m_LastResultPath ) << "\",\n";
        }
    }
    if ( ga_mode )
    {
        stream << "  \"ga\": { \"population\": 8, \"generations\": 4, "
                  "\"time_budget_s\": 300, \"objective\": \"max_ld\" },\n";
        if ( !forward_mode )
        {
            const std::string seed = ( !m_CasePath.empty() && FileExists( m_CasePath ) )
                                         ? m_CasePath : m_LastModelPath;
            if ( !seed.empty() && FileExists( seed ) )
            {
                stream << "  \"seed_model\": \"" << JsonEscape( seed ) << "\",\n";
            }
        }
    }
    stream << "  \"provider\": \"" << JsonEscape( preset.id ) << "\",\n";
    stream << "  \"base_url\": \"" << JsonEscape( base_url ) << "\",\n";
    stream << "  \"api_key\": \"\",\n";
    stream << "  \"api_key_env\": \"OPENVSP_AI_API_KEY\",\n";
    stream << "  \"model\": \"" << JsonEscape( model ) << "\",\n";
    stream << "  \"prompt\": \"" << JsonEscape( prompt ) << "\",\n";
    stream << "  \"attachments\": [";
    for ( size_t i = 0; i < m_Attachments.size(); ++i )
    {
        if ( i > 0 )
        {
            stream << ", ";
        }
        stream << "\"" << JsonEscape( m_Attachments[i] ) << "\"";
    }
    stream << "],\n";
    if ( modify_mode && !m_LastModelPath.empty() && FileExists( m_LastModelPath ) )
    {
        stream << "  \"case_model\": \"" << JsonEscape( m_LastModelPath ) << "\",\n";
    }
    else if ( !m_CasePath.empty() && FileExists( m_CasePath ) )
    {
        stream << "  \"case_model\": \"" << JsonEscape( m_CasePath ) << "\",\n";
    }
    stream << "  \"output_dir\": \"" << JsonEscape( output_dir ) << "\",\n";
    stream << "  \"report_template\": \"" << JsonEscape( template_path ) << "\",\n";
    stream << "  \"mode\": \"" << ( ( forward_mode || dynamics_mode || prop_anim_mode ) ? "offline" : "auto" ) << "\",\n";
    stream << "  \"max_iterations\": 4,\n";
    stream << "  \"ui\": \"openvsp-r2\"\n";
    stream << "}\n";
    return stream.str();
}

void AIDesignWindow::FetchModels()
{
    const std::string base_url = Trim( m_BaseUrlInput->value() ? m_BaseUrlInput->value() : "" );
    if ( base_url.empty() )
    {
        fl_alert( "请先填写请求地址（例如: https://api.deepseek.com）。" );
        return;
    }
    if ( m_FetchRunning.load() )
    {
        SetStatus( "正在后台获取模型列表，请稍候...", false );
        return;
    }
    if ( m_FetchThread.joinable() )
    {
        m_FetchThread.join();
    }
    std::string key = m_ApiKeyInput->value() ? m_ApiKeyInput->value() : "";
    const int provider_index = SafeProviderIndex();
    const uint64_t gen = ++m_FetchGen;
    const std::string python = ResolvePython();
    const std::string agent = ResolveAgentScript();
    const std::string ai_dir = ResolveAIDir();
    m_FetchRunning = true;
    if ( m_FetchButton )
    {
        m_FetchButton->deactivate();
    }
    SetStatus( "正在后台获取模型列表...", false );

    try
    {
        m_FetchThread = std::thread( [this, base_url, key, provider_index, gen, python, agent, ai_dir]() mutable
        {
            auto* msg = new FetchModelsMessage();
            msg->gen = gen;
            msg->provider_index = provider_index;
            std::string request_json = "{\"action\":\"list_models\",\"base_url\":\""
                + JsonEscape( base_url ) + "\",\"api_key\":\"" + JsonEscape( key )
                + "\",\"timeout\":15}";
            WipeString( key );
            std::string body;
            std::string error;
            if ( RunProviderRpc( python, agent, ai_dir, request_json, 22000, body, error, &m_CancelRpc ) )
            {
                msg->ok = true;
                msg->ids = ExtractModelIds( body );
                if ( msg->ids.empty() )
                {
                    msg->body_preview = body.substr( 0, 500 );
                }
            }
            else
            {
                msg->ok = false;
                msg->error = error;
            }
            m_FetchRunning = false;
            if ( Fl::awake( PostFetchCB, msg ) != 0 )
            {
                delete msg;
            }
        } );
    }
    catch ( const std::exception& e )
    {
        m_FetchRunning = false;
        if ( m_FetchButton ) m_FetchButton->activate();
        SetStatus( std::string( "启动获取模型列表线程失败: " ) + e.what(), true );
    }
    WipeString( key );
}

void AIDesignWindow::PostFetchCB( void* data )
{
    FetchModelsMessage* msg = static_cast<FetchModelsMessage*>( data );
    if ( !msg )
    {
        return;
    }
    if ( g_AIDesignWindow )
    {
        if ( g_AIDesignWindow->m_FetchButton && !g_AIDesignWindow->m_FetchRunning.load() )
        {
            g_AIDesignWindow->m_FetchButton->activate();
        }
        if ( msg->gen != g_AIDesignWindow->m_FetchGen.load() ||
             msg->provider_index != g_AIDesignWindow->SafeProviderIndex() )
        {
            delete msg;
            return;
        }
        const int idx = ( msg->provider_index >= 0 && msg->provider_index < kProviderCount )
                            ? msg->provider_index : g_AIDesignWindow->SafeProviderIndex();
        const std::string id_key = kProviders[idx].id;
        std::string keep_model = g_AIDesignWindow->m_ModelChoice && g_AIDesignWindow->m_ModelChoice->value()
                                     ? Trim( g_AIDesignWindow->m_ModelChoice->value() ) : "";
        if ( keep_model.empty() )
        {
            const auto it = g_AIDesignWindow->m_ProviderModels.find( id_key );
            if ( it != g_AIDesignWindow->m_ProviderModels.end() )
            {
                keep_model = Trim( it->second );
            }
        }
        auto populate_models = [&]( const std::vector<std::string>& list )
        {
            g_AIDesignWindow->m_ModelChoice->clear();
            bool found = false;
            for ( const std::string& item : list )
            {
                AddModelMenuItem( g_AIDesignWindow->m_ModelChoice, item );
                if ( !keep_model.empty() && item == keep_model )
                {
                    found = true;
                }
            }
            if ( !keep_model.empty() )
            {
                if ( !found )
                {
                    AddModelMenuItem( g_AIDesignWindow->m_ModelChoice, keep_model );
                }
                g_AIDesignWindow->m_ModelChoice->value( keep_model.c_str() );
            }
            else if ( !list.empty() )
            {
                g_AIDesignWindow->m_ModelChoice->value( list.front().c_str() );
            }
            g_AIDesignWindow->m_ModelChoice->update_menubutton();
        };

        const std::vector<std::string> builtin = SplitComma( kProviders[idx].builtin_models );
        if ( !msg->ok )
        {
            if ( !builtin.empty() )
            {
                populate_models( builtin );
                g_AIDesignWindow->SetStatus(
                    "获取模型列表失败，已使用内置清单（可手动输入模型 ID）：" + msg->error, true );
                g_AIDesignWindow->AppendLog( "[error] " + msg->error );
                g_AIDesignWindow->AppendLog( "[status] 内置模型清单: " + std::to_string( builtin.size() ) + " 个" );
            }
            else
            {
                g_AIDesignWindow->SetStatus( "获取模型失败：" + msg->error, true );
                g_AIDesignWindow->AppendLog( "[error] " + msg->error );
            }
        }
        else if ( msg->ids.empty() )
        {
            if ( !builtin.empty() )
            {
                populate_models( builtin );
                g_AIDesignWindow->SetStatus( "未解析到模型 id，已使用内置清单（可手动输入模型 ID）。", true );
            }
            else
            {
                g_AIDesignWindow->SetStatus( "服务器返回成功，但未解析到模型 id。", true );
                g_AIDesignWindow->AppendLog( "[error] /models 响应: " + msg->body_preview );
            }
        }
        else
        {
            populate_models( msg->ids );
            const std::string provider_label = kProviders[idx].label;
            g_AIDesignWindow->SetStatus(
                "已获取 " + std::to_string( msg->ids.size() ) + " 个模型（" + provider_label + "）。", false );
            g_AIDesignWindow->AppendLog( "[status] 模型列表: " + std::to_string( msg->ids.size() ) + " 个" );
            for ( size_t i = 0; i < msg->ids.size() && i < 12; ++i )
            {
                g_AIDesignWindow->AppendLog( "  · " + msg->ids[i] );
            }
        }
    }
    delete msg;
}

void AIDesignWindow::StartDesign( bool ga_mode, bool modify_mode, bool quick_model_only,
                                  bool dynamics_mode, bool prop_anim_mode )
{
    if ( m_Running.load() )
    {
        return;
    }
    const bool on_dyn_tab = IsDynamicsTabActive();
    const bool dyn_mode = ( dynamics_mode || on_dyn_tab ) && !ga_mode && !modify_mode && !quick_model_only && !prop_anim_mode;
    const bool forward_mode = !dyn_mode && ( prop_anim_mode || quick_model_only || IsForwardTabActive() || ( ga_mode && on_dyn_tab ) ) && !modify_mode;
    const std::string python = ResolvePython();
    const std::string agent = ResolveAgentScript();
    const std::string ai_dir = ResolveAIDir();

    if ( python.empty() )
    {
        std::string message = "未找到可用的 Python 3.13 运行时。\n\n";
        if ( !g_PythonLastRejected.empty() )
        {
            message += "检测到的 python.exe 不可用（可能是 Microsoft Store 占位别名）：\n  "
                     + g_PythonLastRejected + "\n\n";
        }
        message += "请任选一种方式修复：\n"
                   "  1) 安装 Python 3.13（64 位），安装时勾选 Add python.exe to PATH；\n"
                   "  2) 设置环境变量 OPENVSP_AI_PYTHON 指向真实 python.exe；\n"
                   "  3) 关闭 Windows 设置 → 应用 → 高级应用设置 → 应用执行别名中的 python.exe / python3.exe。\n\n"
                   "如果使用 R2 安装包，请确认安装目录下存在 ai\\python\\python.exe（内置运行时）。\n"
                   "安装依赖可运行安装目录下的 setup_ai_env.bat。";
        AppendLog( "[error] " + message );
        SetStatus( "未找到可用的 Python 3.13 运行时。", true );
        fl_alert( "%s", message.c_str() );
        return;
    }
    if ( agent.empty() || !FileExists( agent ) )
    {
        const std::string message = "未找到 AI 设计后端 ai_design_agent.py。\n"
                                    "请确认安装目录下存在 ai 文件夹，或设置 OPENVSP_AI_DIR。";
        AppendLog( "[error] " + message );
        SetStatus( "未找到 AI 设计后端。", true );
        fl_alert( "%s", message.c_str() );
        return;
    }

    // 启动前做一次真实探测：拒绝 Store 别名、0 字节占位、3.12 解释器、
    // 缺依赖等“看起来能启动但必定秒退”的环境。探测成功才创建 ai_job.json。
    if ( !g_PythonProbePassed || g_ProbedPython != python )
    {
        SetStatus( "正在检查 Python 3.13 和 AI 依赖...", false );
        AppendLog( "[status] 检查 Python 运行时: " + python
                   + ( g_PythonSource.empty() ? "" : "（来源: " + g_PythonSource + "）" ) );
        const std::string probe_error = ProbePython( python, agent, ai_dir );
        if ( !probe_error.empty() )
        {
            g_PythonProbePassed = false;
            g_ProbedPython = python;
            AppendLog( "[error] " + probe_error );
            SetStatus( "Python 运行时检查失败。", true );
            fl_alert( "%s", probe_error.c_str() );
            return;
        }
        g_PythonProbePassed = true;
        g_ProbedPython = python;
        AppendLog( "[status] Python 3.13 和依赖检查通过。" );
    }

    if ( modify_mode )
    {
        if ( m_LastModelPath.empty() || !FileExists( m_LastModelPath ) )
        {
            fl_alert( "当前还没有可修改的设计模型，请先完成第一轮设计。" );
            return;
        }
        const char* edit = m_PromptInput->value();
        if ( !edit || std::strlen( Trim( edit ).c_str() ) < 3 )
        {
            fl_alert( "请在需求文本框中填写要修改的内容，例如：把翼展改为 3.5 m，并重新校核静稳定。" );
            return;
        }
    }

    if ( !forward_mode && !dyn_mode )
    {
        const char* prompt = m_PromptInput->value();
        if ( ( !prompt || std::strlen( prompt ) < 5 )
             && m_Attachments.empty() && m_CasePath.empty() )
        {
            fl_alert( "请填写设计需求描述，或上传技术文档/.vsp3 案例。" );
            return;
        }
    }

    const std::string key = m_ApiKeyInput->value() ? m_ApiKeyInput->value() : "";
    const bool force_offline = m_OfflineCheck && m_OfflineCheck->value();
    const bool missing_key = key.empty() &&
        !( CurrentProviderId() == "custom" && IsLoopbackModelUrl( GetBaseUrl() ) );
    const bool offline = dyn_mode || forward_mode || ga_mode || missing_key || force_offline;
    if ( !dyn_mode && !forward_mode && missing_key && !force_offline && !ga_mode )
    {
        const int choice = fl_choice( "未填写 API Key：将使用离线内置设计流程（不调用大模型），是否继续？",
                                      "取消", "离线运行", nullptr );
        if ( choice != 1 )
        {
            return;
        }
    }

    StoreCurrentConfig( false );
    if ( m_ConfigDirty )
    {
        SaveSettings();
    }
    m_OutputDir = MakeOutputDir();
    const std::string config_path = JoinPath( m_OutputDir, "ai_job.json" );
    const std::string config = BuildConfigJson( m_OutputDir, ga_mode, modify_mode,
                                                forward_mode, quick_model_only, dyn_mode, prop_anim_mode );
    std::ofstream out( Widen( config_path ), std::ios::binary );
    if ( !out )
    {
        fl_alert( "无法写入任务配置文件。" );
        return;
    }
    out.write( config.data(), static_cast<std::streamsize>( config.size() ) );
    out.flush();
    const bool write_ok = out.good();
    out.close();
    if ( !write_ok || out.fail() )
    {
        fl_alert( "写入任务配置文件失败（磁盘可能已满或无写入权限）。" );
        return;
    }

    std::wstring command = Widen( python );
    command = L"\"" + command + L"\" \"" + Widen( agent ) + L"\" --config \"" +
              Widen( config_path ) + L"\"";
    if ( offline )
    {
        command += L" --offline";
    }
    if ( dyn_mode )
    {
        command += L" --dynamics";
    }
    else if ( forward_mode && !ga_mode )
    {
        command += L" --forward";
    }

    std::string error;
    if ( !StartProcess( python, Narrow( command ), m_OutputDir, offline, error ) )
    {
        fl_alert( "启动设计进程失败：\n%s", error.c_str() );
        return;
    }

    m_ReportPath.clear();
    m_AutoImportOnFinish = quick_model_only;
    m_LastTask = prop_anim_mode ? "prop_anim"
               : ( dyn_mode ? "dynamics"
               : ( ga_mode ? "ga" : ( modify_mode ? "modify" : ( forward_mode ? "forward" : "design" ) ) ) );
    m_LogBuffer->text( "" );
    m_OpenButton->deactivate();
    m_StartButton->deactivate();
    m_GAButton->deactivate();
    if ( m_ModifyButton ) m_ModifyButton->deactivate();
    m_ImportModelButton->deactivate();
    m_StopButton->activate();
    const char* run_msg = prop_anim_mode ? "螺旋桨 3D 旋转与 BEMT 尾迹动画生成中（完成后自动打开内置播放器）... 输出目录: "
                        : ( dyn_mode ? "高保真 VSPAERO 动稳定性求解中（完成后自动回填五模态与曲线）... 输出目录: "
                        : ( ga_mode ? "遗传算法优化运行中... 输出目录: "
                        : ( quick_model_only ? "正向快速建模中（完成后自动载入 OpenVSP 3D 视图）... 输出目录: "
                        : ( forward_mode ? "参数化正向计算运行中... 输出目录: "
                                         : "AI 设计运行中... 输出目录: " ) ) ) );
    SetStatus( std::string( run_msg ) + m_OutputDir, false );
    AppendLog( prop_anim_mode ? "[status] 启动螺旋桨 3D 旋转与螺旋尾迹动画生成（MP4 + GIF + 原生帧序列）"
             : ( dyn_mode ? "[status] 启动高保真 VSPAERO -stab 动稳定性与操纵性后端"
             : ( ga_mode ? "[status] 启动遗传算法优化（GA）"
             : ( forward_mode ? "[status] 启动嵌入式参数化正向设计后端"
                              : "[status] 启动 AI 设计后端" ) ) ) );
    if ( !m_Attachments.empty() )
    {
        AppendLog( "[status] 上传文档 " + std::to_string( m_Attachments.size() )
                   + " 个，将随任务提交给 AI 后端解析：" );
        for ( const std::string& attachment : m_Attachments )
        {
            AppendLog( "         · " + BaseName( attachment ) );
        }
    }
    if ( !m_CasePath.empty() && FileExists( m_CasePath ) )
    {
        AppendLog( "[status] 上传案例: " + BaseName( m_CasePath )
                   + "（将作为修改/优化基线）" );
    }
    AppendLog( "         Python: " + python
               + ( g_PythonSource.empty() ? "" : "（来源: " + g_PythonSource + "）" ) );
    AppendLog( "         Agent : " + agent );
    AppendLog( "         输出  : " + m_OutputDir );
    if ( ga_mode )
    {
        AppendLog( "[status] 任务：遗传算法优化（按当前工况优化几何，输出优化模型与 GA 报告）" );
    }
    if ( offline )
    {
        AppendLog( "[status] 离线模式：不调用大模型，使用内置规则设计。" );
    }
}

bool AIDesignWindow::StartProcess( const std::string& exe_path, const std::string& command,
                                   const std::string& work_dir, bool offline_mode,
                                   std::string& error )
{
    error.clear();

    SECURITY_ATTRIBUTES attributes;
    attributes.nLength = sizeof( attributes );
    attributes.lpSecurityDescriptor = nullptr;
    attributes.bInheritHandle = TRUE;

    HANDLE read_pipe = nullptr;
    HANDLE write_pipe = nullptr;
    if ( !CreatePipe( &read_pipe, &write_pipe, &attributes, 0 ) )
    {
        error = "创建管道失败。";
        return false;
    }
    SetHandleInformation( read_pipe, HANDLE_FLAG_INHERIT, 0 );

    HANDLE stdin_read = nullptr;
    HANDLE stdin_write = nullptr;
    if ( !CreatePipe( &stdin_read, &stdin_write, &attributes, 0 ) )
    {
        CloseHandle( read_pipe );
        CloseHandle( write_pipe );
        error = "创建标准输入管道失败。";
        return false;
    }
    SetHandleInformation( stdin_write, HANDLE_FLAG_INHERIT, 0 );

    PROCESS_INFORMATION process;
    std::memset( &process, 0, sizeof( process ) );

    // 使用独立 Unicode 环境块向子进程传递配置与临时 API Key，不修改 vsp.exe 父进程环境块，
    // 并在 CreateProcessW 返回后立即使用 SecureZeroMemory 擦除明文副本。
    std::string api_key = ( !offline_mode && m_ApiKeyInput && m_ApiKeyInput->value() )
                              ? m_ApiKeyInput->value() : "";
    const std::string ai_dir = ResolveAIDir();
    std::vector<std::pair<std::wstring, std::wstring>> env_overrides = {
        { L"PYTHONIOENCODING", L"utf-8" },
        { L"PYTHONUTF8", L"1" },
    };
    if ( !ai_dir.empty() )
    {
        env_overrides.emplace_back( L"OPENVSP_AI_DIR", Widen( ai_dir ) );
        env_overrides.emplace_back( L"OPENVSP_R2_ROOT", Widen( JoinPath( ai_dir, ".." ) ) );
    }
    std::vector<std::wstring> env_unset;
    if ( !api_key.empty() )
    {
        env_overrides.emplace_back( L"OPENVSP_AI_API_KEY", Widen( api_key ) );
        WipeString( api_key );
    }
    else
    {
        env_unset.push_back( L"OPENVSP_AI_API_KEY" );
    }

    std::string app_dir;
    try
    {
        app_dir = vsp::l10n::ExecutableDirectory().u8string();
    }
    catch ( ... )
    {
        app_dir.clear();
    }
    // Only override OPENVSP_ROOT when this install actually ships the Python API;
    // otherwise let the backend fall back to its own OpenVSP discovery.
    if ( !app_dir.empty()
         && FileExists( JoinPath( app_dir, "vspaero.exe" ) )
         && FileExists( JoinPath( app_dir, "python\\openvsp\\openvsp\\_vsp.pyd" ) ) )
    {
        env_overrides.emplace_back( L"OPENVSP_ROOT", Widen( app_dir ) );
    }

    std::vector<wchar_t> env_block = BuildChildEnvironmentBlock( env_overrides, env_unset );
    for ( auto& kv : env_overrides )
    {
        if ( !kv.second.empty() )
        {
            SecureZeroMemory( &kv.second[0], kv.second.size() * sizeof( wchar_t ) );
        }
    }

    const std::wstring wide_exe = Widen( exe_path );
    std::wstring command_line = Widen( command );
    std::vector<wchar_t> command_buffer( command_line.begin(), command_line.end() );
    command_buffer.push_back( L'\0' );

    // 使用 Win32 Job Object + PROC_THREAD_ATTRIBUTE_JOB_LIST 在内核创建进程时直接绑定进程树，
    // 避免使用 CREATE_SUSPENDED + ResumeThread 挂起恢复线程模式。
    HANDLE job = CreateJobObjectW( nullptr, nullptr );
    if ( job )
    {
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION jeli{};
        jeli.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        SetInformationJobObject( job, JobObjectExtendedLimitInformation, &jeli, sizeof( jeli ) );
    }

    STARTUPINFOEXW startup_ex;
    std::memset( &startup_ex, 0, sizeof( startup_ex ) );
    startup_ex.StartupInfo.cb = sizeof( STARTUPINFOEXW );
    startup_ex.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup_ex.StartupInfo.hStdOutput = write_pipe;
    startup_ex.StartupInfo.hStdError = write_pipe;
    startup_ex.StartupInfo.hStdInput = stdin_read;

    SIZE_T attr_size = 0;
    InitializeProcThreadAttributeList( nullptr, 1, 0, &attr_size );
    std::vector<unsigned char> attr_buf( attr_size > 0 ? attr_size : 1, 0 );
    LPPROC_THREAD_ATTRIBUTE_LIST attr_list =
        reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>( attr_buf.data() );
    bool attr_initialized = false;
    bool job_bound_in_attr = false;
    if ( job && attr_size > 0
         && InitializeProcThreadAttributeList( attr_list, 1, 0, &attr_size ) )
    {
        attr_initialized = true;
        if ( UpdateProcThreadAttribute( attr_list, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST,
                                        &job, sizeof( HANDLE ), nullptr, nullptr ) )
        {
            startup_ex.lpAttributeList = attr_list;
            job_bound_in_attr = true;
        }
    }

    const std::wstring work_dir_wide = Widen( work_dir );
    DWORD create_flags = CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT;
    LPSTARTUPINFOW startup_ptr = &startup_ex.StartupInfo;
    if ( job_bound_in_attr )
    {
        create_flags |= EXTENDED_STARTUPINFO_PRESENT;
    }
    else
    {
        startup_ex.StartupInfo.cb = sizeof( STARTUPINFOW );
    }

    const BOOL ok = CreateProcessW(
        wide_exe.empty() ? nullptr : wide_exe.c_str(),
        command_buffer.data(), nullptr, nullptr, TRUE,
        create_flags, env_block.data(),
        work_dir_wide.empty() ? nullptr : work_dir_wide.c_str(),
        startup_ptr, &process );

    if ( !env_block.empty() )
    {
        SecureZeroMemory( env_block.data(), env_block.size() * sizeof( wchar_t ) );
    }
    if ( attr_initialized )
    {
        DeleteProcThreadAttributeList( attr_list );
    }
    CloseHandle( write_pipe );
    CloseHandle( stdin_read );
    CloseHandle( stdin_write );

    if ( !ok )
    {
        const DWORD last = GetLastError();
        if ( job )
        {
            CloseHandle( job );
        }
        CloseHandle( read_pipe );
        error = "CreateProcess failed, error " + std::to_string( last ) + "。";
        return false;
    }

    if ( job && !job_bound_in_attr )
    {
        if ( !AssignProcessToJobObject( job, process.hProcess ) )
        {
            CloseHandle( job );
            job = nullptr;
        }
    }
    CloseHandle( process.hThread );
    {
        std::lock_guard<std::mutex> lock( m_ProcessMutex );
        m_ProcessHandle = process.hProcess;
        m_JobHandle = job;
        m_ProcessId = process.dwProcessId;
        m_ReadPipe = read_pipe;
    }
    m_Running = true;
    m_StopRequested = false;
    m_FinishPending = false;
    m_PendingExitCode = 0;
    try
    {
        m_ReaderThread = std::thread( &AIDesignWindow::ReadProcessOutput, this );
    }
    catch ( const std::exception& e )
    {
        m_Running = false;
        m_FinishPending = false;
        {
            std::lock_guard<std::mutex> lock( m_ProcessMutex );
            if ( m_JobHandle )
            {
                TerminateJobObject( static_cast<HANDLE>( m_JobHandle ), 1 );
                CloseHandle( static_cast<HANDLE>( m_JobHandle ) );
                m_JobHandle = nullptr;
            }
            else if ( m_ProcessHandle )
            {
                TerminateProcess( static_cast<HANDLE>( m_ProcessHandle ), 1 );
            }
            if ( m_ProcessHandle )
            {
                CloseHandle( static_cast<HANDLE>( m_ProcessHandle ) );
                m_ProcessHandle = nullptr;
            }
            if ( m_ReadPipe )
            {
                CloseHandle( static_cast<HANDLE>( m_ReadPipe ) );
                m_ReadPipe = nullptr;
            }
            m_ProcessId = 0;
        }
        error = std::string( "启动日志读取线程失败: " ) + e.what();
        return false;
    }
    Fl::remove_timeout( FinishPollCB, this );
    Fl::add_timeout( 0.25, FinishPollCB, this );
    return true;
}

void AIDesignWindow::ReadProcessOutput()
{
    HANDLE read_pipe = nullptr;
    HANDLE process = nullptr;
    {
        std::lock_guard<std::mutex> lock( m_ProcessMutex );
        read_pipe = static_cast<HANDLE>( m_ReadPipe );
        process = static_cast<HANDLE>( m_ProcessHandle );
    }

    std::string pending;
    bool suppressed_thin_warning = false;
    char buffer[4096];
    DWORD received = 0;
    while ( read_pipe && ReadFile( read_pipe, buffer, sizeof( buffer ), &received, nullptr ) &&
            received > 0 )
    {
        pending.append( buffer, received );
        size_t start = 0;
        size_t pos = std::string::npos;
        while ( ( pos = pending.find( '\n', start ) ) != std::string::npos )
        {
            std::string line = pending.substr( start, pos - start );
            start = pos + 1;
            if ( !line.empty() && line.back() == '\r' )
            {
                line.pop_back();
            }
            if ( line.find( "VSPAERO_THIN" ) != std::string::npos
                 && line.find( "GetSetIndex" ) != std::string::npos )
            {
                if ( !suppressed_thin_warning )
                {
                    suppressed_thin_warning = true;
                    auto* warn_msg = new LogMessage{
                        "[warn] 已隐藏 OpenVSP 的已知无害日志（VSPAERO_THIN 初次查找），不影响计算。" };
                    if ( Fl::awake( PostLogCB, warn_msg ) != 0 )
                    {
                        delete warn_msg;
                    }
                }
                continue;
            }
            if ( !line.empty() )
            {
                auto* log_msg = new LogMessage{ std::move( line ) };
                if ( Fl::awake( PostLogCB, log_msg ) != 0 )
                {
                    delete log_msg;
                }
            }
        }
        if ( start > 0 )
        {
            pending.erase( 0, start );
        }
    }
    if ( !pending.empty() && pending.back() == '\r' )
    {
        pending.pop_back();
    }
    if ( !pending.empty() )
    {
        auto* tail_msg = new LogMessage{ std::move( pending ) };
        if ( Fl::awake( PostLogCB, tail_msg ) != 0 )
        {
            delete tail_msg;
        }
    }

    DWORD exit_code = 1;
    if ( process )
    {
        WaitForSingleObject( process, INFINITE );
        if ( !GetExitCodeProcess( process, &exit_code ) )
        {
            exit_code = 1;
        }
    }
    {
        std::lock_guard<std::mutex> lock( m_ProcessMutex );
        if ( m_ReadPipe )
        {
            CloseHandle( static_cast<HANDLE>( m_ReadPipe ) );
            m_ReadPipe = nullptr;
        }
        if ( m_ProcessHandle )
        {
            CloseHandle( static_cast<HANDLE>( m_ProcessHandle ) );
            m_ProcessHandle = nullptr;
        }
        if ( m_JobHandle )
        {
            CloseHandle( static_cast<HANDLE>( m_JobHandle ) );
            m_JobHandle = nullptr;
        }
        m_ProcessId = 0;
    }

    m_PendingExitCode.store( static_cast<int>( exit_code ) );
    m_FinishPending.store( true );
    auto* fin_msg = new FinishedMessage{ static_cast<int>( exit_code ) };
    if ( Fl::awake( PostFinishedCB, fin_msg ) != 0 )
    {
        delete fin_msg;
    }
}

void AIDesignWindow::PostLogCB( void* data )
{
    LogMessage* message = static_cast<LogMessage*>( data );
    if ( message )
    {
        if ( g_AIDesignWindow )
        {
            g_AIDesignWindow->AppendLog( message->text );
        }
        delete message;
    }
}

void AIDesignWindow::PostStatusCB( void* data )
{
    StatusMessage* message = static_cast<StatusMessage*>( data );
    if ( message )
    {
        if ( g_AIDesignWindow )
        {
            g_AIDesignWindow->SetStatus( message->text, message->error );
        }
        delete message;
    }
}

void AIDesignWindow::PostFinishedCB( void* data )
{
    FinishedMessage* message = static_cast<FinishedMessage*>( data );
    if ( message )
    {
        if ( g_AIDesignWindow )
        {
            g_AIDesignWindow->ProcessFinished( message->code );
        }
        delete message;
    }
}

void AIDesignWindow::FinishPollCB( void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( !window )
    {
        return;
    }
    if ( window->m_FinishPending.load() )
    {
        window->ProcessFinished( window->m_PendingExitCode.load() );
        return;
    }
    if ( window->m_Running.load() )
    {
        Fl::repeat_timeout( 0.25, FinishPollCB, window );
    }
}

void AIDesignWindow::ProcessFinished( int exit_code )
{
    Fl::remove_timeout( FinishPollCB, this );
    if ( !m_Running.exchange( false ) && !m_FinishPending.load() )
    {
        return;
    }
    m_FinishPending.store( false );
    m_StartButton->activate();
    m_GAButton->activate();
    m_StopButton->deactivate();

    if ( m_ReaderThread.joinable() )
    {
        m_ReaderThread.join();
    }

    if ( m_StopRequested.load() )
    {
        m_StopRequested = false;
        m_AutoImportOnFinish = false;
        SetStatus( "已停止设计进程。", false );
        AppendLog( "[status] 用户已停止设计进程。" );
        return;
    }

    bool ok = false;
    bool degraded = false;
    bool unmet = false;
    bool invalid_solver = false;
    std::string current_model;
    if ( !m_OutputDir.empty() )
    {
        const std::string result_path = JoinPath( m_OutputDir, "result.json" );
        std::ifstream in( Widen( result_path ), std::ios::binary );
        if ( in )
        {
            std::ostringstream stream;
            stream << in.rdbuf();
            const std::string result = stream.str();
            const std::string ok_value = ExtractJsonBool( result, "ok" );
            ok = exit_code == 0 && ( ok_value == "true" || ok_value == "True" );
            degraded = ExtractJsonBool( result, "degraded" ) == "true";
            unmet = ExtractJsonBool( result, "target_met" ) == "false";
            invalid_solver = ExtractJsonBool( result, "solver_ok" ) == "false";
            const std::string report = ExtractJsonString( result, "report_path" );
            if ( !report.empty() && FileExists( report ) )
            {
                m_ReportPath = report;
                m_OpenButton->activate();
            }
            const std::string model = ExtractJsonString( result, "model_path" );
            if ( !model.empty() && FileExists( model ) )
            {
                current_model = model;
            }
            const std::string notes = ExtractJsonString( result, "llm_summary" );
            if ( !notes.empty() )
            {
                AppendLog( "[模型建议，非验收结论] " + notes );
            }
            const std::string summary = ExtractJsonString( result, "summary" );
            if ( !summary.empty() )
            {
                AppendLog( "[summary] " + summary );
            }
            const std::string error = ExtractJsonString( result, "error" );
            if ( !error.empty() )
            {
                AppendLog( "[error] " + error );
            }
        }
    }

    if ( ok && current_model.empty() && !m_OutputDir.empty() )
    {
        current_model = FindNewestVsp3( m_OutputDir );
    }
    // Keep both paths paired with the same successful design, including after a failed retry.
    if ( ok )
    {
        m_LastModelPath = current_model;
        m_LastResultPath = current_model.empty() ? "" : JoinPath( m_OutputDir, "result.json" );
    }
    if ( !m_LastModelPath.empty() && FileExists( m_LastModelPath ) )
    {
        m_ImportModelButton->activate();
        if ( m_ModifyButton ) m_ModifyButton->activate();
    }

    if ( ok )
    {
        const bool was_ga = ( m_LastTask == "ga" );
        const bool was_fwd = ( m_LastTask == "forward" );
        const bool was_dyn = ( m_LastTask == "dynamics" );
        const bool was_prop_anim = ( m_LastTask == "prop_anim" );
        const bool auto_import = m_AutoImportOnFinish;
        m_AutoImportOnFinish = false;

        // 只要本次输出目录生成了 dynamics_ui.txt，自动回填到原生动稳定性面板
        if ( !m_OutputDir.empty() && m_DynamicsPanel )
        {
            const std::string dyn_ui = JoinPath( m_OutputDir, "dynamics_ui.txt" );
            if ( FileExists( dyn_ui ) && m_DynamicsPanel->LoadFromUiFile( dyn_ui ) )
            {
                AppendLog( "[status] 已将 VSPAERO -stab 高保真动稳定性结果自动载入界面（五模态 + 时域曲线 + s 平面极点）。" );
            }
        }

        // 若本次输出目录生成了螺旋桨动画（MP4 / GIF / 原生帧序列），自动绑定内置播放器
        if ( !m_OutputDir.empty() && m_ForwardHost )
        {
            const std::string bin_p = JoinPath( m_OutputDir, "prop_anim_preview.bin" );
            const std::string mp4_p = JoinPath( m_OutputDir, "prop_animation.mp4" );
            const std::string gif_p = JoinPath( m_OutputDir, "prop_animation.gif" );
            if ( FileExists( bin_p ) )
            {
                m_ForwardHost->SetPropellerAnimation( bin_p,
                                                      FileExists( mp4_p ) ? mp4_p : "",
                                                      FileExists( gif_p ) ? gif_p : "" );
                AppendLog( "[status] 螺旋桨 3D 旋转与尾迹动画已就绪，可点击“播放已生成动画…”在原生内置播放器回放。" );
                if ( was_prop_anim )
                {
                    SetStatus( "螺旋桨 3D 旋转与尾迹动画生成完成，已打开原生内置播放器！", false );
                    m_ForwardHost->OpenPropellerAnimationPlayer();
                    return;
                }
            }
        }

        if ( invalid_solver || unmet || degraded )
        {
            std::string status = "计算结束：";
            if ( invalid_solver ) status += "求解结果未通过校验；";
            if ( unmet ) status += "设计目标未满足；";
            if ( degraded ) status += "已降级或回退；";
            SetStatus( status + "请核对计算摘要及报告。", true );
            return;
        }
        if ( auto_import && !m_LastModelPath.empty() && FileExists( m_LastModelPath ) && g_ImportModelHandler )
        {
            if ( g_ImportModelHandler( m_LastModelPath ) )
            {
                SetStatus( "正向快速建模完成，已自动载入 OpenVSP 三维主视图！", false );
                AppendLog( "[status] 已自动将正向模型载入 OpenVSP 三维主视图: " + m_LastModelPath );
                return;
            }
        }
        SetStatus( ( was_dyn ? "高保真动稳定性求解完成（已回填五模态与曲线）。报告: "
                   : ( was_ga ? "优化完成。模型: "
                   : ( was_fwd ? "正向设计完成。报告: " : "设计完成。报告: " ) ) )
                   + ( was_ga
                           ? ( m_LastModelPath.empty() ? "(未返回路径)" : m_LastModelPath )
                           : ( m_ReportPath.empty()
                                   ? ( m_LastModelPath.empty() ? "(已完成)" : m_LastModelPath )
                                   : m_ReportPath ) ), false );
        AppendLog( was_dyn ? "[status] 高保真 VSPAERO 动稳定性分析完成，已回填界面；可切换 3D 姿态 / s 平面极点图或点击“打开设计报告”。"
                 : ( was_ga ? "[status] 遗传算法优化完成，可点击“导入OpenVSP”导入模型，"
                              "或“打开设计报告”查看 GA 报告。"
                            : "[status] 计算完成，可点击“打开设计报告”或“导入OpenVSP”在三维主视图编辑。" ) );
    }
    else if ( exit_code == 0 )
    {
        SetStatus( "后端进程结束，但未读取到成功结果；请查看日志和 result.json。", true );
        AppendLog( "[error] 后端进程 exit code 0，但 result.json 缺失或 ok!=true。输出目录: "
                   + m_OutputDir );
    }
    else
    {
        const std::string reason = ExplainExitCode( exit_code );
        SetStatus( "后端进程异常退出（exit code " + std::to_string( exit_code )
                   + "：" + reason + "）。", true );
        AppendLog( "[error] 后端进程异常退出（exit code " + std::to_string( exit_code )
                   + "：" + reason + "）。" );
        if ( !m_OutputDir.empty() )
        {
            AppendLog( "[error] 输出目录: " + m_OutputDir
                       + "；若 result.json 不存在，通常是解释器或 ai_design_agent.py 没有真正启动。" );
        }
    }
}

void AIDesignWindow::StopDesign()
{
    if ( !m_Running.load() )
    {
        return;
    }
    m_StopRequested = true;
    {
        std::lock_guard<std::mutex> lock( m_ProcessMutex );
        if ( m_JobHandle )
        {
            TerminateJobObject( static_cast<HANDLE>( m_JobHandle ), 1 );
        }
        else if ( m_ProcessHandle )
        {
            TerminateProcess( static_cast<HANDLE>( m_ProcessHandle ), 1 );
        }
    }
    SetStatus( "已请求停止 AI 设计进程（含子求解器）。", true );
}

void AIDesignWindow::OpenReport()
{
    if ( m_ReportPath.empty() || !FileExists( m_ReportPath ) )
    {
        fl_alert( "尚未生成报告文件。" );
        return;
    }
    const std::wstring path = Widen( m_ReportPath );
    const INT_PTR rc = reinterpret_cast<INT_PTR>(
        ShellExecuteW( nullptr, L"open", path.c_str(), nullptr, nullptr, SW_SHOWNORMAL ) );
    if ( rc <= 32 )
    {
        SetStatus( "无法打开报告文件（错误码 " + std::to_string( rc ) + "）。", true );
        fl_alert( "无法打开报告文件：%s\n（ShellExecute 错误码 %lld）",
                  m_ReportPath.c_str(), static_cast<long long>( rc ) );
    }
}

void AIDesignWindow::AppendLog( const std::string& line )
{
    if ( !m_LogBuffer || !m_LogDisplay )
    {
        return;
    }
    m_LogBuffer->append( line.c_str() );
    m_LogBuffer->append( "\n" );
    const int len = m_LogBuffer->length();
    if ( len > 400000 )
    {
        int cut = len - 200000;
        // Advance past UTF-8 continuation bytes and prefer cutting cleanly at a newline.
        while ( cut < len )
        {
            const unsigned char ch = static_cast<unsigned char>( m_LogBuffer->byte_at( cut ) );
            if ( ch == '\n' )
            {
                ++cut;
                break;
            }
            if ( ( ch & 0xC0 ) != 0x80 && cut > len - 196000 )
            {
                break;
            }
            ++cut;
        }
        if ( cut > 0 && cut <= len )
        {
            m_LogBuffer->remove( 0, cut );
        }
    }
    m_LogDisplay->insert_position( m_LogBuffer->length() );
    m_LogDisplay->show_insert_position();
}

void AIDesignWindow::SetStatus( const std::string& text, bool error )
{
    if ( !m_StatusBox )
    {
        return;
    }
    m_StatusBox->copy_label( text.c_str() );
    m_StatusBox->labelcolor( error ? FL_RED : FL_DARK_GREEN );
    m_StatusBox->redraw();
}

void AIDesignWindow::ImportCurrentModel()
{
    std::string path = m_LastModelPath;
    if ( ( path.empty() || !FileExists( path ) ) && !m_OutputDir.empty() )
    {
        path = FindNewestVsp3( m_OutputDir );
    }
    if ( path.empty() || !FileExists( path ) )
    {
        fl_alert( "还没有可导入的模型。\n请先点击“开始设计”或“遗传算法优化”。" );
        return;
    }
    if ( !g_ImportModelHandler )
    {
        fl_alert( "当前 OpenVSP 未注册模型导入接口，无法导入。" );
        return;
    }
    if ( g_ImportModelHandler( path ) )
    {
        AppendLog( "[status] 已导入模型到当前 OpenVSP：" + path );
        SetStatus( "模型已导入当前 OpenVSP，可在主窗口中编辑。", false );
        hide();
    }
    else
    {
        fl_alert( "模型导入失败：%s", path.c_str() );
    }
}

void AIDesignWindow::UploadCaseFile()
{
    if ( m_Running.load() )
    {
        fl_alert( "设计正在运行，请等待完成后再上传案例。" );
        return;
    }

    Fl_Native_File_Chooser chooser;
    chooser.title( "选择 OpenVSP 案例（.vsp3）" );
    chooser.type( Fl_Native_File_Chooser::BROWSE_FILE );
    chooser.filter( "OpenVSP 模型\t*.vsp3\n所有文件\t*.*" );
    if ( chooser.show() != 0 )
    {
        return;
    }
    const char* filename = chooser.filename();
    if ( !filename )
    {
        return;
    }
    const std::string path = filename;
    if ( !FileExists( path ) )
    {
        fl_alert( "文件不存在：%s", path.c_str() );
        return;
    }
    if ( ExtensionLower( path ) != ".vsp3" )
    {
        fl_alert( "上传案例仅支持 .vsp3 文件。" );
        return;
    }
    m_CasePath = path;
    RefreshCaseList();
    AppendLog( "[status] 已上传案例: " + path + "（将作为修改/优化基线）" );
}

void AIDesignWindow::ClearCaseFile()
{
    if ( m_CasePath.empty() )
    {
        return;
    }
    m_CasePath.clear();
    RefreshCaseList();
    AppendLog( "[status] 已清空上传案例。" );
}

void AIDesignWindow::RefreshCaseList()
{
    if ( !m_CaseOutput || !m_ClearCaseButton )
    {
        return;
    }
    if ( m_CasePath.empty() )
    {
        m_CaseOutput->value( "未上传案例（可选：.vsp3；作为修改/优化基线）" );
        m_ClearCaseButton->deactivate();
        return;
    }
    m_CaseOutput->value( BaseName( m_CasePath ).c_str() );
    m_CaseOutput->tooltip( m_CasePath.c_str() );
    m_ClearCaseButton->activate();
}

void AIDesignWindow::UploadDocuments()
{
    if ( m_Running.load() )
    {
        fl_alert( "设计正在运行，请等待完成后再上传文档。" );
        return;
    }

    Fl_Native_File_Chooser chooser;
    chooser.title( "选择设计输入文档或翼型 .dat 文件" );
    chooser.type( Fl_Native_File_Chooser::BROWSE_MULTI_FILE );
    chooser.filter( "设计文档与翼型\t*.docx;*.pdf;*.xlsx;*.xls;*.txt;*.md;*.csv;*.json;*.log;*.dat;*.af\n"
                    "翼型坐标文件\t*.dat;*.af\n"
                    "所有文件\t*.*" );
    if ( chooser.show() != 0 )
    {
        return;
    }

    int added = 0;
    for ( int i = 0; i < chooser.count(); ++i )
    {
        const char* filename = chooser.filename( i );
        if ( !filename )
        {
            continue;
        }
        const std::string path = filename;
        if ( !FileExists( path ) )
        {
            continue;
        }
        if ( ExtensionLower( path ) == ".doc" )
        {
            fl_alert( "暂不支持旧版 .doc，请用 Word 另存为 .docx 后再上传。" );
            continue;
        }
        if ( !IsSupportedAttachment( path ) )
        {
            fl_alert( "不支持的文件类型：%s\n支持 docx/pdf/xlsx/xls/txt/md/csv/json/log。",
                      BaseName( path ).c_str() );
            continue;
        }
        if ( m_Attachments.size() >= 20 )
        {
            fl_alert( "最多上传 20 个文档。" );
            break;
        }
        if ( std::find( m_Attachments.begin(), m_Attachments.end(), path )
             != m_Attachments.end() )
        {
            continue;
        }
        m_Attachments.push_back( path );
        ++added;
    }

    if ( added == 0 )
    {
        return;
    }
    RefreshAttachmentList();
    AppendLog( "[status] 已添加 " + std::to_string( added )
               + " 个设计输入文档（由 AI 后端解析技术参数/设备选型并与需求合并）:" );
    for ( const std::string& attachment : m_Attachments )
    {
        AppendLog( "         · " + BaseName( attachment ) );
    }
}

void AIDesignWindow::ClearAttachments()
{
    if ( m_Attachments.empty() )
    {
        return;
    }
    m_Attachments.clear();
    RefreshAttachmentList();
    AppendLog( "[status] 已清空上传文档。" );
}

void AIDesignWindow::RefreshAttachmentList()
{
    if ( !m_AttachmentOutput || !m_ClearAttachmentsButton )
    {
        return;
    }
    if ( m_Attachments.empty() )
    {
        m_AttachmentOutput->value( "未上传文档（可选：Word/PDF/Excel/TXT 等技术资料）" );
        m_ClearAttachmentsButton->deactivate();
        return;
    }

    std::string text;
    for ( size_t i = 0; i < m_Attachments.size(); ++i )
    {
        if ( i > 0 )
        {
            text += "；";
        }
        text += BaseName( m_Attachments[i] );
    }
    text += "（" + std::to_string( m_Attachments.size() ) + " 个）";
    m_AttachmentOutput->value( text.c_str() );
    m_AttachmentOutput->tooltip( "已上传文档；AI 后端将解析其中的技术参数与设备选型" );
    m_ClearAttachmentsButton->activate();
}

void AIDesignWindow::FetchCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->FetchModels();
    }
}

void AIDesignWindow::UploadCaseCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->UploadCaseFile();
    }
}

void AIDesignWindow::ClearCaseCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->ClearCaseFile();
    }
}

void AIDesignWindow::UploadCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->UploadDocuments();
    }
}

void AIDesignWindow::ClearCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->ClearAttachments();
    }
}

void AIDesignWindow::StartCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->StartDesign( false );
    }
}

void AIDesignWindow::GACB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->StartDesign( true );
    }
}

void AIDesignWindow::ModifyCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->StartDesign( false, true );
    }
}

void AIDesignWindow::ImportModelCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->ImportCurrentModel();
    }
}

void AIDesignWindow::StopCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->StopDesign();
    }
}

void AIDesignWindow::OpenCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->OpenReport();
    }
}

void AIDesignWindow::CloseCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        if ( window->m_DynamicsPanel ) window->m_DynamicsPanel->StopAnimation();
        if ( window->m_ForwardHost ) window->m_ForwardHost->StopPropellerSpin();
        window->StoreCurrentConfig( false );
        if ( window->m_ConfigDirty )
        {
            window->SaveSettings();
        }
        window->hide();
    }
}

std::string AIDesignWindow::CurrentProviderId() const
{
    int index = m_ProviderChoice ? m_ProviderChoice->value() : 0;
    if ( index < 0 || index >= kProviderCount )
    {
        index = 0;
    }
    return kProviders[index].id;
}

void AIDesignWindow::StoreCurrentConfig( bool explicit_save, int provider_index )
{
    if ( !m_ApiKeyInput || !m_ProviderChoice )
    {
        return;
    }
    if ( provider_index < 0 || provider_index >= kProviderCount )
    {
        provider_index = m_ProviderChoice ? m_ProviderChoice->value() : 0;
        if ( provider_index < 0 || provider_index >= kProviderCount ) provider_index = 0;
    }
    const std::string id = kProviders[provider_index].id;
    const std::string key = m_ApiKeyInput->value() ? m_ApiKeyInput->value() : "";
    const std::string base = Trim( m_BaseUrlInput && m_BaseUrlInput->value()
                                       ? m_BaseUrlInput->value() : "" );
    const std::string model = Trim( m_ModelChoice && m_ModelChoice->value()
                                        ? m_ModelChoice->value() : "" );
    if ( explicit_save )
    {
        if ( key.empty() )
        {
            m_ProviderKeys.erase( id );
            m_DirtyKeyIds.erase( id );
            m_ErasedKeyIds.insert( id );
            m_ConfigDirty = true;
        }
        else
        {
            const auto it_k = m_ProviderKeys.find( id );
            if ( it_k == m_ProviderKeys.end() || it_k->second != key )
            {
                m_ProviderKeys[id] = key;
                m_DirtyKeyIds.insert( id );
                m_ErasedKeyIds.erase( id );
                m_ConfigDirty = true;
            }
        }
    }
    else if ( !key.empty() )
    {
        // Remember in-memory keys when switching provider so they are not lost.
        const auto it_k = m_ProviderKeys.find( id );
        if ( it_k == m_ProviderKeys.end() || it_k->second != key )
        {
            m_ProviderKeys[id] = key;
            m_DirtyKeyIds.insert( id );
            m_ErasedKeyIds.erase( id );
            m_ConfigDirty = true;
        }
    }
    // 请求地址和模型也按服务商分别保存；仅在相对已加载/已保存值发生变更时标脏。
    if ( !base.empty() )
    {
        const auto it_b = m_ProviderBases.find( id );
        if ( it_b == m_ProviderBases.end() || it_b->second != base )
        {
            m_ProviderBases[id] = base;
            m_DirtyBaseIds.insert( id );
            m_ConfigDirty = true;
        }
    }
    if ( !model.empty() )
    {
        const auto it_m = m_ProviderModels.find( id );
        if ( it_m == m_ProviderModels.end() || it_m->second != model )
        {
            m_ProviderModels[id] = model;
            m_DirtyModelIds.insert( id );
            m_ConfigDirty = true;
        }
    }
}

void AIDesignWindow::SaveApiKey()
{
    StoreCurrentConfig( true );
    const bool saved_ok = SaveSettings();
    const int index = SafeProviderIndex();
    std::string key = m_ApiKeyInput && m_ApiKeyInput->value()
                          ? m_ApiKeyInput->value() : "";
    if ( key.empty() )
    {
        if ( saved_ok )
        {
            SetStatus( "已清除该服务商保存的 API Key（不会写入磁盘）。", true );
            AppendLog( "[status] 已清除 " + std::string( kProviders[index].label )
                       + " 的本地 API Key。" );
        }
        else
        {
            SetStatus( "写入本地配置失败，未能清除磁盘上的旧记录。", true );
            AppendLog( "[error] 保存配置失败，请检查 %LOCALAPPDATA%\\OpenVSP-R2 写入权限。" );
        }
        return;
    }
    WipeString( key );
    if ( !saved_ok )
    {
        SetStatus( "API Key DPAPI 加密或配置写入失败，未保存明文。", true );
        AppendLog( "[error] API Key 加密或写入本地配置文件失败，拒绝以明文落盘。" );
        return;
    }
    SetStatus( "API Key 与请求地址已加密保存到本机，正在验证...", false );
    AppendLog( "[status] API Key、请求地址与模型已加密保存（仅本机，当前用户可解密）。" );
    StartVerifyKey();
}

std::string AIDesignWindow::GetBaseUrl() const
{
    if ( !m_BaseUrlInput || !m_BaseUrlInput->value() )
    {
        return std::string();
    }
    return Trim( m_BaseUrlInput->value() );
}

void AIDesignWindow::UpdateBaseUrlChoices( int provider_index, const std::string& preferred )
{
    if ( !m_BasePresetChoice || !m_BaseUrlInput )
    {
        return;
    }
    if ( provider_index < 0 || provider_index >= kProviderCount )
    {
        provider_index = 0;
    }
    const std::vector<std::string> urls = ProviderBaseUrls( provider_index );
    const std::vector<std::string> labels = ProviderBaseLabels( provider_index );

    m_BasePresetChoice->clear();
    for ( const std::string& label : labels )
    {
        m_BasePresetChoice->add( label.c_str() );
    }
    m_BasePresetChoice->add( "自定义…" );

    std::string want = Trim( preferred );
    if ( want.empty() && !urls.empty() )
    {
        want = urls.front();
    }
    int selected = static_cast<int>( urls.size() );  // 默认最后一项：自定义
    for ( size_t i = 0; i < urls.size(); ++i )
    {
        if ( urls[i] == want )
        {
            selected = static_cast<int>( i );
            break;
        }
    }
    m_BasePresetChoice->value( selected );
    if ( selected >= 0 && selected < static_cast<int>( urls.size() ) )
    {
        m_BaseUrlInput->value( urls[selected].c_str() );
    }
    else
    {
        m_BaseUrlInput->value( want.c_str() );
    }
}

void AIDesignWindow::BasePresetCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( !window || !window->m_BasePresetChoice || !window->m_BaseUrlInput )
    {
        return;
    }
    const int provider = window->m_ProviderChoice ? window->m_ProviderChoice->value() : 0;
    const std::vector<std::string> urls = ProviderBaseUrls( provider );
    const int selected = window->m_BasePresetChoice->value();
    if ( selected >= 0 && selected < static_cast<int>( urls.size() ) )
    {
        window->m_BaseUrlInput->value( urls[selected].c_str() );
        window->StoreCurrentConfig( false );
        window->SaveSettings();
        if ( window->m_ApiKeyInput && window->m_ApiKeyInput->value()
             && window->m_ApiKeyInput->value()[0] )
        {
            window->StartVerifyKey();
        }
    }
    else
    {
        window->m_BaseUrlInput->value( "" );
        window->m_BaseUrlInput->take_focus();
    }
}

void AIDesignWindow::BaseUrlInputCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( !window )
    {
        return;
    }
    window->StoreCurrentConfig( false );
    window->SaveSettings();
    if ( window->m_ApiKeyInput && window->m_ApiKeyInput->value()
         && window->m_ApiKeyInput->value()[0] )
    {
        window->StartVerifyKey();
    }
}

void AIDesignWindow::SwitchProvider( int provider_index )
{
    if ( provider_index < 0 || provider_index >= kProviderCount )
    {
        return;
    }
    // Invalidate any in-flight model fetch / key verification from the previous provider.
    ++m_FetchGen;
    ++m_VerifyGen;
    // 回调触发时 Fl_Choice 的 value() 已经是新服务商；当前输入框/Key 仍属于旧服务商，
    // 必须先按旧的 m_LastProviderIndex 存储，否则会把旧地址/Key 写到新服务商名下。
    StoreCurrentConfig( false, m_LastProviderIndex );
    ApplyProvider( provider_index, true );
    const std::string id = kProviders[provider_index].id;
    const auto saved_base = m_ProviderBases.find( id );
    if ( saved_base != m_ProviderBases.end() && !saved_base->second.empty() )
    {
        UpdateBaseUrlChoices( provider_index, saved_base->second );
    }
    else
    {
        UpdateBaseUrlChoices( provider_index, "" );
    }
    const auto saved_model = m_ProviderModels.find( id );
    if ( saved_model != m_ProviderModels.end() && !saved_model->second.empty() )
    {
        m_ModelChoice->clear();
        const std::vector<std::string> builtin =
            SplitComma( kProviders[provider_index].builtin_models );
        bool found = false;
        for ( const std::string& item : builtin )
        {
            AddModelMenuItem( m_ModelChoice, item );
            if ( item == saved_model->second ) found = true;
        }
        if ( !found )
        {
            AddModelMenuItem( m_ModelChoice, saved_model->second );
        }
        m_ModelChoice->value( saved_model->second.c_str() );
        m_ModelChoice->update_menubutton();
    }
    const auto key = m_ProviderKeys.find( id );
    if ( key != m_ProviderKeys.end() && !key->second.empty() )
    {
        m_ApiKeyInput->value( key->second.c_str() );
        SetStatus( "已切换到 " + std::string( kProviders[provider_index].label )
                   + "，正在验证已保存的 API Key...", false );
        StartVerifyKey();
    }
    else
    {
        m_ApiKeyInput->value( "" );
        SetStatus( "已切换到 " + std::string( kProviders[provider_index].label )
                   + "，尚未保存 API Key；填写后点“保存”。", false );
    }
    if ( m_LastProviderIndex != provider_index )
    {
        m_DirtyProvider = true;
        m_ConfigDirty = true;
    }
    m_LastProviderIndex = provider_index;
    StoreCurrentConfig( false, m_LastProviderIndex );
    if ( m_ConfigDirty )
    {
        SaveSettings();
    }
}

void AIDesignWindow::StartVerifyKey()
{
    if ( !m_ApiKeyInput || !m_ProviderChoice )
    {
        return;
    }
    std::string key = m_ApiKeyInput->value() ? m_ApiKeyInput->value() : "";
    const std::string base = Trim( m_BaseUrlInput->value()
                                       ? m_BaseUrlInput->value() : "" );
    if ( key.empty() )
    {
        SetStatus( "未填写 API Key，无法验证。", true );
        return;
    }
    if ( base.empty() )
    {
        WipeString( key );
        SetStatus( "未填写请求地址，无法验证 API Key。", true );
        return;
    }
    if ( m_VerifyRunning.load() )
    {
        WipeString( key );
        SetStatus( "正在验证 API Key，请稍候...", false );
        return;
    }
    if ( m_VerifyThread.joinable() )
    {
        m_VerifyThread.join();
    }
    const int index = SafeProviderIndex();
    const uint64_t gen = ++m_VerifyGen;
    const std::string model = m_ModelChoice && m_ModelChoice->value()
                                  ? Trim( m_ModelChoice->value() ) : "";
    const std::string python = ResolvePython();
    const std::string agent = ResolveAgentScript();
    const std::string ai_dir = ResolveAIDir();
    m_VerifyRunning = true;
    try
    {
        m_VerifyThread = std::thread( [this, base, key, index, gen, model, python, agent, ai_dir]() mutable
        {
            std::string body;
            std::string error;
            bool ok = false;
            std::string text;
            if ( model.empty() )
            {
                text = "API Key 验证失败：未选择模型。";
            }
            else
            {
                // 由带官方数字签名的内置 Python 执行最小连通性校验，主程序本身不发起外部网络请求。
                std::string request_json = "{\"action\":\"verify_key\",\"base_url\":\""
                    + JsonEscape( base ) + "\",\"api_key\":\"" + JsonEscape( key )
                    + "\",\"model\":\"" + JsonEscape( model ) + "\",\"timeout\":20}";
                WipeString( key );
                if ( !RunProviderRpc( python, agent, ai_dir, request_json, 25000, body, error, &m_CancelRpc ) )
                {
                    text = "Key 验证失败: " + error;
                }
                else
                {
                    ok = true;
                    text = "Key 验证成功: " + std::string( kProviders[index].label )
                           + " / " + model;
                }
            }
            WipeString( key );
            m_VerifyRunning = false;
            auto* msg = new VerifyMessage{ gen, index, ok, text };
            if ( Fl::awake( PostVerifyCB, msg ) != 0 )
            {
                delete msg;
            }
        } );
    }
    catch ( const std::exception& e )
    {
        m_VerifyRunning = false;
        SetStatus( std::string( "启动 API Key 验证线程失败: " ) + e.what(), true );
    }
    WipeString( key );
}

void AIDesignWindow::PostVerifyCB( void* data )
{
    VerifyMessage* message = static_cast<VerifyMessage*>( data );
    if ( message )
    {
        if ( g_AIDesignWindow &&
             message->gen == g_AIDesignWindow->m_VerifyGen.load() &&
             message->provider_index == g_AIDesignWindow->SafeProviderIndex() )
        {
            g_AIDesignWindow->SetStatus( message->text, !message->ok );
            g_AIDesignWindow->AppendLog( std::string( message->ok ? "[status] " : "[warn] " )
                                         + message->text );
        }
        delete message;
    }
}

void AIDesignWindow::SaveKeyCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window )
    {
        window->SaveApiKey();
    }
}

void AIDesignWindow::ModelCB( Fl_Widget*, void* data )
{
    AIDesignWindow* window = static_cast<AIDesignWindow*>( data );
    if ( window && window->m_ApiKeyInput && window->m_ApiKeyInput->value()
         && window->m_ApiKeyInput->value()[0] )
    {
        window->StoreCurrentConfig( false );
        window->SaveSettings();
        window->StartVerifyKey();
    }
}

void AIDesignWindow::LoadSettings()
{
    const std::string path = SettingsPath();
    if ( path.empty() )
    {
        return;
    }
    std::ifstream in( Widen( path ), std::ios::binary );
    if ( !in )
    {
        return;
    }
    int provider = 0;
    std::string legacy_base;
    std::string legacy_model;
    std::string legacy_key;
    std::map<std::string, std::string> keys;
    std::map<std::string, std::string> bases;
    std::map<std::string, std::string> models;
    bool saw_plaintext_key = false;
    std::string line;
    while ( std::getline( in, line ) )
    {
        const size_t equals = line.find( '=' );
        if ( equals == std::string::npos )
        {
            continue;
        }
        const std::string name = Trim( line.substr( 0, equals ) );
        std::string value = Trim( line.substr( equals + 1 ) );
        if ( name == "provider" )
        {
            provider = std::atoi( value.c_str() );
        }
        else if ( name == "base_url" )
        {
            legacy_base = StripLineBreaks( value );
        }
        else if ( name == "model" )
        {
            legacy_model = StripLineBreaks( value );
        }
        else if ( name == "api_key" )
        {
            legacy_key = value;
        }
        else if ( name.rfind( "api_key_", 0 ) == 0 )
        {
            const std::string id = name.substr( 8 );
            bool is_plain = false;
            std::string plain = UnprotectSecret( value, &is_plain );
            if ( is_plain )
            {
                saw_plaintext_key = true;
            }
            if ( !id.empty() && !plain.empty() )
            {
                keys[id] = std::move( plain );
            }
            WipeString( plain );
        }
        else if ( name.rfind( "base_url_", 0 ) == 0 )
        {
            const std::string id = name.substr( 9 );
            if ( !id.empty() && !value.empty() )
            {
                bases[id] = StripLineBreaks( value );
            }
        }
        else if ( name.rfind( "model_", 0 ) == 0 )
        {
            const std::string id = name.substr( 6 );
            if ( !id.empty() && !value.empty() )
            {
                models[id] = StripLineBreaks( value );
            }
        }
        WipeString( value );
    }
    if ( provider < 0 || provider >= kProviderCount )
    {
        provider = 0;
    }
    // migrate old single-key/single-address format to the current provider
    if ( !legacy_key.empty() )
    {
        bool is_plain = false;
        std::string plain = UnprotectSecret( legacy_key, &is_plain );
        if ( is_plain )
        {
            saw_plaintext_key = true;
        }
        const std::string current_id = kProviders[provider].id;
        if ( !plain.empty() && keys.find( current_id ) == keys.end() )
        {
            keys[current_id] = std::move( plain );
        }
        WipeString( plain );
    }
    WipeString( legacy_key );
    if ( saw_plaintext_key )
    {
        AppendLog( "[warn] 检测到本地配置中存在未加密的旧版明文 API Key，建议点击“保存”升级为 DPAPI 加密存储。" );
    }
    if ( !legacy_base.empty() )
    {
        const std::string current_id = kProviders[provider].id;
        if ( bases.find( current_id ) == bases.end() )
        {
            bases[current_id] = legacy_base;
        }
    }
    if ( !legacy_model.empty() )
    {
        const std::string current_id = kProviders[provider].id;
        if ( models.find( current_id ) == models.end() )
        {
            models[current_id] = legacy_model;
        }
    }
    for ( auto& kv : m_ProviderKeys )
    {
        WipeString( kv.second );
    }
    m_ProviderKeys = std::move( keys );
    m_ProviderBases = std::move( bases );
    m_ProviderModels = std::move( models );
    m_ProviderChoice->value( provider );
    m_LastProviderIndex = provider;
    ApplyProvider( provider, false );

    const std::string id = kProviders[provider].id;
    const std::vector<std::string> default_bases = ProviderBaseUrls( provider );
    std::string base = default_bases.empty() ? std::string() : default_bases.front();
    const auto saved_base = m_ProviderBases.find( id );
    if ( saved_base != m_ProviderBases.end() && !saved_base->second.empty() )
    {
        base = saved_base->second;
    }
    UpdateBaseUrlChoices( provider, base );

    m_ModelChoice->clear();
    const std::vector<std::string> builtin = SplitComma( kProviders[provider].builtin_models );
    for ( const std::string& item : builtin )
    {
        AddModelMenuItem( m_ModelChoice, item );
    }
    std::string model = builtin.empty() ? std::string() : builtin.front();
    const auto saved_model = m_ProviderModels.find( id );
    if ( saved_model != m_ProviderModels.end() && !saved_model->second.empty() )
    {
        model = saved_model->second;
    }
    bool model_found = false;
    for ( const std::string& item : builtin )
    {
        if ( item == model )
        {
            model_found = true;
            break;
        }
    }
    if ( !model.empty() )
    {
        if ( !model_found )
        {
            AddModelMenuItem( m_ModelChoice, model );
        }
        m_ModelChoice->value( model.c_str() );
        m_ModelChoice->update_menubutton();
    }

    const auto key = m_ProviderKeys.find( id );
    if ( key != m_ProviderKeys.end() && !key->second.empty() )
    {
        m_ApiKeyInput->value( key->second.c_str() );
    }
    m_ConfigDirty = false;
    m_DirtyProvider = false;
    m_DirtyBaseIds.clear();
    m_DirtyModelIds.clear();
    m_DirtyKeyIds.clear();
    m_ErasedKeyIds.clear();
}

bool AIDesignWindow::SaveSettings() const
{
    const std::string path = SettingsPath();
    if ( path.empty() )
    {
        return false;
    }
    // 先从磁盘重读最新配置，仅覆盖本窗口确实修改过的键，避免覆盖其它并发窗口的新配置。
    int merged_provider = m_ProviderChoice ? m_ProviderChoice->value() : 0;
    std::string merged_legacy_base;
    std::string merged_legacy_model;
    std::map<std::string, std::string> merged_bases;
    std::map<std::string, std::string> merged_models;
    std::map<std::string, std::string> merged_encrypted_keys;
    bool has_disk = false;
    {
        std::ifstream existing( Widen( path ), std::ios::binary );
        if ( existing )
        {
            has_disk = true;
            std::string line;
            while ( std::getline( existing, line ) )
            {
                const size_t equals = line.find( '=' );
                if ( equals == std::string::npos )
                {
                    continue;
                }
                const std::string name = Trim( line.substr( 0, equals ) );
                const std::string value = StripLineBreaks( Trim( line.substr( equals + 1 ) ) );
                if ( name == "provider" && !m_DirtyProvider )
                {
                    merged_provider = std::atoi( value.c_str() );
                }
                else if ( name == "base_url" )
                {
                    merged_legacy_base = value;
                }
                else if ( name == "model" )
                {
                    merged_legacy_model = value;
                }
                else if ( name.rfind( "base_url_", 0 ) == 0 )
                {
                    const std::string id = name.substr( 9 );
                    if ( !id.empty() && !value.empty() ) merged_bases[id] = value;
                }
                else if ( name.rfind( "model_", 0 ) == 0 )
                {
                    const std::string id = name.substr( 6 );
                    if ( !id.empty() && !value.empty() ) merged_models[id] = value;
                }
                else if ( name.rfind( "api_key_", 0 ) == 0 )
                {
                    const std::string id = name.substr( 8 );
                    if ( !id.empty() && !value.empty() ) merged_encrypted_keys[id] = value;
                }
            }
        }
    }
    if ( !has_disk )
    {
        merged_bases = m_ProviderBases;
        merged_models = m_ProviderModels;
    }
    else
    {
        for ( const std::string& id : m_DirtyBaseIds )
        {
            const auto it = m_ProviderBases.find( id );
            if ( it != m_ProviderBases.end() && !it->second.empty() ) merged_bases[id] = it->second;
        }
        for ( const std::string& id : m_DirtyModelIds )
        {
            const auto it = m_ProviderModels.find( id );
            if ( it != m_ProviderModels.end() && !it->second.empty() ) merged_models[id] = it->second;
        }
    }
    const std::string active_id = CurrentProviderId();
    const std::string base = StripLineBreaks( m_BaseUrlInput && m_BaseUrlInput->value()
                                                  ? Trim( m_BaseUrlInput->value() ) : "" );
    const std::string model = StripLineBreaks( m_ModelChoice && m_ModelChoice->value()
                                                   ? Trim( m_ModelChoice->value() ) : "" );
    if ( !has_disk || m_DirtyProvider || m_DirtyBaseIds.count( active_id ) )
    {
        merged_legacy_base = base;
    }
    if ( !has_disk || m_DirtyProvider || m_DirtyModelIds.count( active_id ) )
    {
        merged_legacy_model = model;
    }
    if ( merged_provider < 0 || merged_provider >= kProviderCount )
    {
        merged_provider = 0;
    }
    for ( const std::string& id : m_ErasedKeyIds )
    {
        merged_encrypted_keys.erase( id );
    }
    // Only DPAPI-encrypted blobs are written; plaintext key never touches disk.
    bool secrets_ok = true;
    if ( !has_disk )
    {
        for ( const auto& item : m_ProviderKeys )
        {
            if ( item.first.empty() || item.second.empty() ) continue;
            const std::string protected_key = ProtectSecret( item.second );
            if ( !protected_key.empty() ) merged_encrypted_keys[item.first] = protected_key;
            else secrets_ok = false;
        }
    }
    else
    {
        for ( const std::string& id : m_DirtyKeyIds )
        {
            const auto it = m_ProviderKeys.find( id );
            if ( it == m_ProviderKeys.end() || it->second.empty() ) continue;
            const std::string protected_key = ProtectSecret( it->second );
            if ( !protected_key.empty() ) merged_encrypted_keys[id] = protected_key;
            else secrets_ok = false;
        }
    }

    const std::string tmp_path = path + "." + std::to_string( GetCurrentProcessId() ) + ".tmp";
    const std::wstring w_tmp = Widen( tmp_path );
    const std::wstring w_path = Widen( path );
    std::ofstream out( w_tmp, std::ios::binary | std::ios::trunc );
    if ( !out )
    {
        return false;
    }
    out << "provider=" << merged_provider << "\n";
    out << "base_url=" << merged_legacy_base << "\n";
    out << "model=" << merged_legacy_model << "\n";
    for ( const auto& item : merged_bases )
    {
        if ( !item.first.empty() && !item.second.empty() )
        {
            out << "base_url_" << StripLineBreaks( item.first ) << "=" << StripLineBreaks( item.second ) << "\n";
        }
    }
    for ( const auto& item : merged_models )
    {
        if ( !item.first.empty() && !item.second.empty() )
        {
            out << "model_" << StripLineBreaks( item.first ) << "=" << StripLineBreaks( item.second ) << "\n";
        }
    }
    for ( const auto& item : merged_encrypted_keys )
    {
        if ( !item.first.empty() && !item.second.empty() )
        {
            out << "api_key_" << StripLineBreaks( item.first ) << "=" << StripLineBreaks( item.second ) << "\n";
        }
    }
    out.flush();
    const bool write_ok = out.good();
    out.close();
    if ( !secrets_ok || !write_ok || out.fail() )
    {
        DeleteFileW( w_tmp.c_str() );
        return false;
    }
    if ( !MoveFileExW( w_tmp.c_str(), w_path.c_str(),
                       MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH ) )
    {
        DeleteFileW( w_tmp.c_str() );
        return false;
    }
    m_ConfigDirty = false;
    m_DirtyProvider = false;
    m_DirtyBaseIds.clear();
    m_DirtyModelIds.clear();
    m_DirtyKeyIds.clear();
    m_ErasedKeyIds.clear();
    return true;
}


