#ifdef WIN32
#undef _HAS_STD_BYTE
#define _HAS_STD_BYTE 0
#endif

#include "GuiLanguageSettings.h"

#include <FL/Fl.H>
#include <FL/Fl_Preferences.H>
#include <FL/fl_ask.H>

#include <cstdio>
#include <cstdlib>
#include <string>
#ifdef _WIN32
#include <windows.h>
#endif

namespace
{
using vsp::l10n::Language;

Language NormalizeLanguage( Language language )
{
    return language == Language::English ? Language::English
                                         : Language::SimplifiedChinese;
}

#ifdef _WIN32
struct FontFamilySearch
{
    std::wstring family;
    bool found = false;
};

int CALLBACK FindFontFamilyProc( const LOGFONTW* font,
                                 const TEXTMETRICW*,
                                 DWORD,
                                 LPARAM context )
{
    auto* search = reinterpret_cast<FontFamilySearch*>( context );
    if ( font == nullptr || search == nullptr )
    {
        return 1;
    }

    if ( _wcsicmp( font->lfFaceName, search->family.c_str() ) == 0 )
    {
        search->found = true;
        return 0; // stop enumeration
    }
    return 1; // continue enumeration
}

bool IsFontFamilyAvailable( const char* family )
{
    if ( family == nullptr || family[0] == '\0' )
    {
        return false;
    }

    const int wide_length =
        MultiByteToWideChar( CP_UTF8, 0, family, -1, nullptr, 0 );
    if ( wide_length <= 1 )
    {
        return false;
    }

    FontFamilySearch search;
    search.family.resize( static_cast<size_t>( wide_length ), L'\0' );
    MultiByteToWideChar( CP_UTF8, 0, family, -1, &search.family[0],
                         wide_length );
    search.family.pop_back(); // drop the terminating NUL

    HDC device = GetDC( nullptr );
    if ( device == nullptr )
    {
        return false;
    }

    LOGFONTW filter = {};
    filter.lfCharSet = DEFAULT_CHARSET;
    if ( search.family.size() < static_cast<size_t>( LF_FACESIZE ) )
    {
        wcsncpy_s( filter.lfFaceName, LF_FACESIZE, search.family.c_str(), _TRUNCATE );
    }
    EnumFontFamiliesExW( device, &filter,
                         reinterpret_cast<FONTENUMPROCW>( FindFontFamilyProc ),
                         reinterpret_cast<LPARAM>( &search ), 0 );
    ReleaseDC( nullptr, device );
    return search.found;
}

struct FontFamily
{
    const char* regular;
    const char* bold;
    const char* italic;
    const char* bold_italic;
};

void SetFontFamily( Fl_Font base, const FontFamily& family )
{
    Fl::set_font( base, family.regular );
    Fl::set_font( base + 1, family.bold );
    Fl::set_font( base + 2, family.italic );
    Fl::set_font( base + 3, family.bold_italic );
}
#endif
}

vsp::l10n::Language ReadPreferredLanguage( Fl_Preferences& app )
{
    char language_code[16] = {};
    app.get( "Language", language_code, "zh_CN",
             static_cast<int>( sizeof( language_code ) ) );
    if ( std::string( language_code ) == "en_US" )
    {
        return vsp::l10n::Language::English;
    }
    return vsp::l10n::Language::SimplifiedChinese;
}

void WritePreferredLanguage( Fl_Preferences& app,
                             vsp::l10n::Language language )
{
    app.set( "Language", vsp::l10n::LocalizationManager::CodeFromLanguage(
                              NormalizeLanguage( language ) ) );
}

vsp::l10n::Language GetPreferredLanguage()
{
    Fl_Preferences preferences( Fl_Preferences::USER_L, "openvsp.org", "VSP" );
    Fl_Preferences application( preferences, "Application" );
    return ReadPreferredLanguage( application );
}

void SetPreferredLanguage( vsp::l10n::Language language )
{
    Fl_Preferences preferences( Fl_Preferences::USER_L, "openvsp.org", "VSP" );
    Fl_Preferences application( preferences, "Application" );
    WritePreferredLanguage( application, language );
    preferences.flush();
}

void SetOpenVSPLanguageEnvironment( vsp::l10n::Language language )
{
    const char* code = vsp::l10n::LocalizationManager::CodeFromLanguage(
        NormalizeLanguage( language ) );
#ifdef _WIN32
    _putenv_s( "OPENVSP_LANG", code );
#else
    setenv( "OPENVSP_LANG", code, 1 );
#endif
}

void InitializeGuiLocalization()
{
    using namespace vsp::l10n;

    const Language language = GetPreferredLanguage();
    SetOpenVSPLanguageEnvironment( language );

    const std::filesystem::path catalog_path = DefaultChineseCatalogPath();
    CatalogError error;
    if ( !LocalizationManager::Instance().Initialize(
             language, catalog_path.u8string(), error ) )
    {
        static bool diagnostic_reported = false;
        if ( !diagnostic_reported )
        {
            std::fprintf( stderr,
                          "OpenVSP localization catalog could not be loaded: %s\n",
                          error.message.c_str() );
            diagnostic_reported = true;
        }
    }
    ConfigureGuiDialogLabels();
}

void ConfigureGuiDialogLabels()
{
    // FLTK retains these pointers for later modal dialogs.
    static std::string labels[5];
    const char* sources[] = { "No", "Yes", "OK", "Cancel", "Close" };
    for ( int i = 0; i < 5; ++i )
    {
        labels[i] = vsp::l10n::Tr( sources[i], "gui.button" );
    }
    fl_no = labels[0].c_str();
    fl_yes = labels[1].c_str();
    fl_ok = labels[2].c_str();
    fl_cancel = labels[3].c_str();
    fl_close = labels[4].c_str();
}

bool LoadBundledGuiFonts()
{
#ifdef _WIN32
    static const bool loaded = [] {
        const auto directory = vsp::l10n::ExecutableDirectory() / "fonts";
        const auto regular = directory / "NotoSansCJKsc-Regular.otf";
        const auto bold = directory / "NotoSansCJKsc-Bold.otf";
        std::error_code error;
        if (!std::filesystem::is_regular_file(regular, error) ||
            !std::filesystem::is_regular_file(bold, error))
            return false;
        const int regular_count = AddFontResourceExW(regular.c_str(), FR_PRIVATE, nullptr);
        const int bold_count = AddFontResourceExW(bold.c_str(), FR_PRIVATE, nullptr);
        if (regular_count && bold_count)
            return true;
        if (regular_count)
            RemoveFontResourceExW(regular.c_str(), FR_PRIVATE, nullptr);
        if (bold_count)
            RemoveFontResourceExW(bold.c_str(), FR_PRIVATE, nullptr);
        return false;
    }();
    return loaded;
#else
    return false;
#endif
}

void ConfigureGuiFonts()
{
#ifdef _WIN32
    const bool bundled_fonts = LoadBundledGuiFonts();
    static const FontFamily microsoft_yahei_ui = {
        " Microsoft YaHei UI", "BMicrosoft YaHei UI",
        "IMicrosoft YaHei UI", "PMicrosoft YaHei UI" };
    static const FontFamily arial = {
        " Arial", "BArial", "IArial", "PArial" };
    static const FontFamily noto = {
        " Noto Sans CJK SC", "BNoto Sans CJK SC",
        "INoto Sans CJK SC", "PNoto Sans CJK SC" };
    static const FontFamily consolas = {
        " Consolas", "BConsolas", "IConsolas", "PConsolas" };
    static const FontFamily courier_new = {
        " Courier New", "BCourier New", "ICourier New", "PCourier New" };

    SetFontFamily( FL_HELVETICA,
                   IsFontFamilyAvailable( "Microsoft YaHei UI" )
                       ? microsoft_yahei_ui
                       : (bundled_fonts ? noto : arial) );
    SetFontFamily( FL_COURIER,
                   IsFontFamilyAvailable( "Consolas" ) ? consolas
                                                        : courier_new );
#endif
}
