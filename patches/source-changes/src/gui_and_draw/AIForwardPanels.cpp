//
// OpenVSP R2 Embedded Forward Design Panels (Native FLTK)
// Released under the NASA Open Source Agreement (NOSA) version 1.3.
//

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <objidl.h>
#include <gdiplus.h>
#include <shellapi.h>

#pragma comment(lib, "gdiplus.lib")
#pragma comment(lib, "shell32.lib")

#include "AIForwardPanels.h"

#include <FL/Fl.H>
#include <FL/Fl_Box.H>
#include <FL/Fl_Button.H>
#include <FL/Fl_Check_Button.H>
#include <FL/Fl_Choice.H>
#include <FL/Fl_Double_Window.H>
#include <FL/Fl_Float_Input.H>
#include <FL/Fl_Hold_Browser.H>
#include <FL/Fl_Hor_Value_Slider.H>
#include <FL/Fl_Input.H>
#include <FL/Fl_Int_Input.H>
#include <FL/Fl_Multiline_Output.H>
#include <FL/Fl_Native_File_Chooser.H>
#include <FL/Fl_RGB_Image.H>
#include <FL/Fl_Tabs.H>
#include <FL/fl_draw.H>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <memory>
#include <new>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

namespace
{

constexpr double kPi = 3.14159265358979323846;
constexpr double kGravity = 9.80665;

double ClampD( double v, double lo, double hi )
{
    return v < lo ? lo : ( v > hi ? hi : v );
}

std::wstring WidenUtf8( const std::string& value )
{
    if ( value.empty() ) return std::wstring();
    const int needed = MultiByteToWideChar( CP_UTF8, 0, value.c_str(), -1, nullptr, 0 );
    if ( needed <= 0 ) return std::wstring();
    std::wstring out( static_cast<size_t>( needed ), L'\0' );
    MultiByteToWideChar( CP_UTF8, 0, value.c_str(), -1, &out[0], needed );
    if ( !out.empty() && out.back() == L'\0' ) out.pop_back();
    return out;
}

std::string NarrowUtf8( const std::wstring& value )
{
    if ( value.empty() ) return std::string();
    const int needed = WideCharToMultiByte( CP_UTF8, 0, value.c_str(), -1, nullptr, 0, nullptr, nullptr );
    if ( needed <= 0 ) return std::string();
    std::string out( static_cast<size_t>( needed ), '\0' );
    WideCharToMultiByte( CP_UTF8, 0, value.c_str(), -1, &out[0], needed, nullptr, nullptr );
    if ( !out.empty() && out.back() == '\0' ) out.pop_back();
    return out;
}

std::string TrimStr( const std::string& s )
{
    const size_t b = s.find_first_not_of( " \t\r\n" );
    if ( b == std::string::npos ) return std::string();
    const size_t e = s.find_last_not_of( " \t\r\n" );
    return s.substr( b, e - b + 1 );
}

std::string LowerStr( std::string s )
{
    std::transform( s.begin(), s.end(), s.begin(),
                    []( unsigned char c ) { return static_cast<char>( std::tolower( c ) ); } );
    return s;
}

std::string JsonEsc( const std::string& value )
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
                char buf[8];
                std::snprintf( buf, sizeof( buf ), "\\u%04x", c );
                out += buf;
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

double ReadDouble( const Fl_Input* inp, double def_val )
{
    if ( !inp || !inp->value() || !inp->value()[0] ) return def_val;
    char* end = nullptr;
    const double v = std::strtod( inp->value(), &end );
    if ( end == inp->value() || !std::isfinite( v ) ) return def_val;
    return v;
}

int ReadInt( const Fl_Input* inp, int def_val )
{
    if ( !inp || !inp->value() || !inp->value()[0] ) return def_val;
    char* end = nullptr;
    const long v = std::strtol( inp->value(), &end, 10 );
    if ( end == inp->value() ) return def_val;
    return static_cast<int>( v );
}

std::string Fmt( double v, int prec = 2 )
{
    char buf[64];
    std::snprintf( buf, sizeof( buf ), "%.*f", prec, v );
    return std::string( buf );
}

// ISA 标准大气（对流层 + 下平流层近似）
struct IsaAtm
{
    double T = 288.15;
    double P = 101325.0;
    double rho = 1.225;
    double a = 340.294;
};

IsaAtm ComputeIsa( double alt_m )
{
    IsaAtm atm;
    const double h = std::max( -500.0, std::min( 20000.0, alt_m ) );
    if ( h <= 11000.0 )
    {
        atm.T = 288.15 - 0.0065 * h;
        atm.P = 101325.0 * std::pow( atm.T / 288.15, 5.255877 );
    }
    else
    {
        atm.T = 216.65;
        atm.P = 22632.06 * std::exp( -kGravity * ( h - 11000.0 ) / ( 287.05287 * 216.65 ) );
    }
    atm.rho = atm.P / ( 287.05287 * atm.T );
    atm.a = std::sqrt( 1.4 * 287.05287 * atm.T );
    return atm;
}

Fl_Box* MakeLabel( int x, int y, int w, int h, const char* text,
                   Fl_Align align = FL_ALIGN_RIGHT | FL_ALIGN_INSIDE )
{
    Fl_Box* b = new Fl_Box( x, y, w, h, text );
    b->align( align );
    b->labelsize( 12 );
    return b;
}

Fl_Hor_Value_Slider* MakeSlider( int x, int y, int lw, int sw, int h, const char* label,
                                 double lo, double hi, double step, double val,
                                 Fl_Callback* cb, void* data )
{
    Fl_Box* lb = new Fl_Box( x, y, lw, h, label );
    lb->align( FL_ALIGN_RIGHT | FL_ALIGN_INSIDE );
    lb->labelsize( 11 );
    Fl_Hor_Value_Slider* sl = new Fl_Hor_Value_Slider( x + lw + 4, y, sw, h );
    sl->bounds( lo, hi );
    sl->step( step );
    sl->value( val );
    sl->textsize( 11 );
    sl->when( FL_WHEN_CHANGED );
    sl->callback( cb, data );
    return sl;
}

// ---------------------------------------------------------------------------
// 飞行器翼型表（用于整机正向设计）
// ---------------------------------------------------------------------------
struct AircraftAirfoilItem
{
    const char* key;
    const char* label;
    double clmax;
};

const AircraftAirfoilItem kAircraftAirfoils[] = {
    { "auto",      "自动（按构型与工况推荐）",                1.38 },
    { "NACA2412",  "NACA 2412 — 常规固定翼通用",              1.40 },
    { "NACA4412",  "NACA 4412 — 高升力低速无人机",            1.45 },
    { "NACA4415",  "NACA 4415 — 厚翼重载·短距起降",           1.55 },
    { "ClarkY",    "Clark Y — 经典轻型机·失速平缓",           1.50 },
    { "MH45",      "MH 45（反曲）— 无尾飞翼自配平",           1.25 },
    { "MH60",      "MH 60（反曲）— 长航时飞翼巡航",           1.20 },
    { "hs522",     "HS 522（反曲）— 小型高升力飞翼",          1.30 },
    { "NACA23012", "NACA 23012 — 通用巡航·低俯仰力矩",        1.45 },
    { "NACA23015", "NACA 23015 — 厚翼通用巡航",               1.52 },
    { "NACA0012",  "NACA 0012 — 对称·鸭翼或尾翼",             1.10 },
    { "NACA0015",  "NACA 0015 — 厚对称翼型",                  1.15 },
    { "NACA6412",  "NACA 6412 — 高弯度高升力",                1.42 },
    { "SD7062",    "SD7062 — 低雷诺数长航时无人机",           1.48 },
    { "e193",      "Eppler E193 — 低 Re 滑翔与巡航",          1.30 },
    { "e387",      "Eppler E387 — 低 Re 无人机低阻",          1.25 },
    { "s1223",     "S1223 — 超高升力低速重载",                1.60 },
    { "fx63137",   "Wortmann FX 63-137 — 高升力 STOL",        1.65 },
    { "goe417a",   "Goe 417a — 低阻长航时巡航",               1.40 },
};
const int kAircraftAirfoilCount = static_cast<int>( sizeof( kAircraftAirfoils ) / sizeof( kAircraftAirfoils[0] ) );

const char* kAircraftConfigs[] = { "conventional", "vtail", "flying_wing", "canard", "tandem" };
const char* kAircraftConfigLabels[] = {
    "常规尾翼布局（平尾 + 垂尾）",
    "V 尾布局（V-Tail）",
    "飞翼布局（无尾翼身融合）",
    "鸭翼布局（前鸭翼 + 后主翼）",
    "串列翼布局（前后双升力面）"
};

const char* kAircraftEngines[] = { "electric", "piston", "turboprop", "turbojet", "hybrid" };
const char* kAircraftEngineLabels[] = {
    "电动（电机 + 锂电池）",
    "活塞·油动发动机",
    "涡桨发动机（Turboprop）",
    "涡喷发动机（Turbojet）",
    "油电混合动力"
};

// ---------------------------------------------------------------------------
// 螺旋桨翼型表（与 propeller_studio/airfoils.py 19 项严格一致）
// ---------------------------------------------------------------------------
struct PropAirfoilItem
{
    const char* key;
    const char* label;
};

const PropAirfoilItem kPropAirfoils[] = {
    { "auto",      "自动（电动→NACA4412 · 油动→ClarkY · 直升机→NACA0012）" },
    { "clarky",    "Clark Y — 经典油动桨·中速通用" },
    { "naca4412",  "NACA 4412 — 电动·通用低速桨" },
    { "naca4415",  "NACA 4415 — 厚翼大拉力油动桨" },
    { "naca2412",  "NACA 2412 — 通用中速桨" },
    { "naca0012",  "NACA 0012 — 直升机旋翼·对称" },
    { "raf6",      "RAF-6 — 经典低速油动桨" },
    { "e193",      "Eppler 193 — 低 Re 电动·滑翔桨" },
    { "naca4418",  "NACA 4418 — 重载大拉力油动桨" },
    { "naca6412",  "NACA 6412 — 低速重载高升力桨" },
    { "naca2415",  "NACA 2415 — 通用油动桨（中厚）" },
    { "naca0015",  "NACA 0015 — 直升机旋翼·厚对称" },
    { "naca0018",  "NACA 0018 — 大尺寸旋翼·大扭矩低速" },
    { "naca23012", "NACA 23012 — 直升机·升阻均衡" },
    { "e195",      "Eppler 195 — 低 Re 电动·滑翔桨" },
    { "e387",      "Eppler 387 — 低 Re 无人机桨" },
    { "raf38",     "RAF-38 — 经典高速油动桨" },
    { "s1223",     "S1223 — 超低速高升力无人机桨" },
    { "openvsp",   "内置默认（OpenVSP NACA 16 系）" },
};
const int kPropAirfoilCount = static_cast<int>( sizeof( kPropAirfoils ) / sizeof( kPropAirfoils[0] ) );

// 三类桨型默认弦长分布（10 点 r/R 与 c/R，与 prop_profiles.py 一致）
const double kPropRFrac[10] = { 0.20, 0.28, 0.36, 0.44, 0.52, 0.60, 0.70, 0.80, 0.90, 1.00 };
const double kChordElectric[10] = { 0.068, 0.088, 0.104, 0.112, 0.116, 0.115, 0.108, 0.096, 0.076, 0.036 };
const double kChordFuel[10]     = { 0.095, 0.125, 0.145, 0.156, 0.160, 0.158, 0.149, 0.132, 0.102, 0.048 };
const double kChordHeli[10]     = { 0.080, 0.080, 0.080, 0.080, 0.080, 0.080, 0.080, 0.080, 0.078, 0.052 };

// ---------------------------------------------------------------------------
// 翼型几何解析与修型工具（C++ 原生实时预览，与 airfoil_core.py 逻辑一致）
// ---------------------------------------------------------------------------
bool ParseNumPair( const std::string& line, double& out_x, double& out_y )
{
    std::string cleaned = line;
    for ( char& c : cleaned )
    {
        if ( c == ',' || c == '\t' ) c = ' ';
    }
    std::istringstream iss( cleaned );
    double a = 0.0, b = 0.0;
    if ( !( iss >> a >> b ) ) return false;
    if ( !std::isfinite( a ) || !std::isfinite( b ) ) return false;
    out_x = a;
    out_y = b;
    return true;
}

std::vector<std::pair<double, double>> GenerateNaca4Points( const std::string& code_raw, int n_half = 61 )
{
    std::string digits;
    for ( char c : code_raw )
    {
        if ( std::isdigit( static_cast<unsigned char>( c ) ) ) digits.push_back( c );
    }
    while ( digits.size() < 4 ) digits.insert( digits.begin(), '0' );
    if ( digits.size() > 4 ) digits = digits.substr( 0, 4 );
    const double m = ( digits[0] - '0' ) / 100.0;
    const double p = ( digits[1] - '0' ) / 10.0;
    const double t = std::max( 0.02, std::atoi( digits.substr( 2, 2 ).c_str() ) / 100.0 );

    std::vector<std::pair<double, double>> up, lo;
    up.reserve( static_cast<size_t>( n_half ) );
    lo.reserve( static_cast<size_t>( n_half ) );
    for ( int i = 0; i < n_half; ++i )
    {
        const double x = 0.5 * ( 1.0 - std::cos( kPi * i / ( n_half - 1 ) ) );
        const double yt = 5.0 * t * ( 0.2969 * std::sqrt( std::max( 0.0, x ) ) - 0.1260 * x
                                      - 0.3516 * x * x + 0.2843 * x * x * x - 0.1036 * x * x * x * x );
        double yc = 0.0, dy = 0.0;
        if ( m > 1e-6 && p > 1e-6 && p < 0.99 )
        {
            if ( x < p )
            {
                yc = m / ( p * p ) * ( 2.0 * p * x - x * x );
                dy = 2.0 * m / ( p * p ) * ( p - x );
            }
            else
            {
                yc = m / ( ( 1.0 - p ) * ( 1.0 - p ) ) * ( ( 1.0 - 2.0 * p ) + 2.0 * p * x - x * x );
                dy = 2.0 * m / ( ( 1.0 - p ) * ( 1.0 - p ) ) * ( p - x );
            }
        }
        const double th = std::atan( dy );
        up.push_back( { x - yt * std::sin( th ), yc + yt * std::cos( th ) } );
        lo.push_back( { x + yt * std::sin( th ), yc - yt * std::cos( th ) } );
    }
    std::vector<std::pair<double, double>> loop;
    loop.reserve( up.size() + lo.size() );
    for ( int i = static_cast<int>( up.size() ) - 1; i >= 0; --i ) loop.push_back( up[static_cast<size_t>( i )] );
    for ( size_t i = 1; i < lo.size(); ++i ) loop.push_back( lo[i] );
    return loop;
}

bool ParseDatFile( const std::string& path, std::vector<std::pair<double, double>>& pts, std::string& desc )
{
    pts.clear();
    desc.clear();
    std::ifstream in( WidenUtf8( path ), std::ios::binary | std::ios::ate );
    if ( !in ) return false;
    const std::streamoff end_pos = static_cast<std::streamoff>( in.tellg() );
    constexpr std::streamoff kMaxDatBytes = 2 * 1024 * 1024;
    if ( end_pos <= 0 || end_pos > kMaxDatBytes ) return false;
    in.seekg( 0, std::ios::beg );

    std::vector<std::string> lines;
    std::string line;
    bool first_line = true;
    while ( std::getline( in, line ) )
    {
        if ( first_line )
        {
            first_line = false;
            if ( line.size() >= 3 && static_cast<unsigned char>( line[0] ) == 0xEF &&
                 static_cast<unsigned char>( line[1] ) == 0xBB && static_cast<unsigned char>( line[2] ) == 0xBF )
            {
                line.erase( 0, 3 );
            }
        }
        std::string t = TrimStr( line );
        if ( !t.empty() ) lines.push_back( t );
    }
    if ( lines.size() < 12 ) return false;

    size_t start = 0;
    double tx = 0.0, ty = 0.0;
    if ( !ParseNumPair( lines[0], tx, ty ) )
    {
        desc = lines[0];
        start = 1;
    }

    int n_up = -1, n_lo = -1;
    if ( start < lines.size() && ParseNumPair( lines[start], tx, ty ) )
    {
        if ( tx >= 5.0 && ty >= 5.0 && std::fabs( tx - std::round( tx ) ) < 1e-6 &&
             std::fabs( ty - std::round( ty ) ) < 1e-6 )
        {
            const int cu = static_cast<int>( std::round( tx ) );
            const int cl = static_cast<int>( std::round( ty ) );
            int numeric_after = 0;
            for ( size_t i = start + 1; i < lines.size(); ++i )
            {
                double a, b;
                if ( ParseNumPair( lines[i], a, b ) ) ++numeric_after;
            }
            if ( cu + cl == numeric_after )
            {
                n_up = cu;
                n_lo = cl;
                ++start;
            }
        }
    }

    std::vector<std::pair<double, double>> raw;
    raw.reserve( lines.size() );
    for ( size_t i = start; i < lines.size(); ++i )
    {
        double a = 0.0, b = 0.0;
        if ( ParseNumPair( lines[i], a, b ) ) raw.push_back( { a, b } );
    }
    if ( raw.size() < 10 ) return false;

    if ( n_up > 0 && n_lo > 0 && static_cast<int>( raw.size() ) >= n_up + n_lo )
    {
        std::vector<std::pair<double, double>> up( raw.begin(), raw.begin() + n_up );
        std::vector<std::pair<double, double>> lo( raw.begin() + n_up, raw.begin() + n_up + n_lo );
        if ( up.front().first > up.back().first ) std::reverse( up.begin(), up.end() );
        if ( lo.front().first > lo.back().first ) std::reverse( lo.begin(), lo.end() );
        pts.reserve( up.size() + lo.size() );
        for ( int i = static_cast<int>( up.size() ) - 1; i >= 0; --i ) pts.push_back( up[static_cast<size_t>( i )] );
        for ( size_t i = 1; i < lo.size(); ++i ) pts.push_back( lo[i] );
    }
    else
    {
        pts = std::move( raw );
    }

    double xmin = pts[0].first, xmax = pts[0].first;
    size_t i_le = 0;
    for ( size_t i = 0; i < pts.size(); ++i )
    {
        if ( pts[i].first < xmin ) { xmin = pts[i].first; i_le = i; }
        if ( pts[i].first > xmax ) xmax = pts[i].first;
    }
    const double chord = xmax - xmin;
    if ( chord <= 1e-6 ) return false;
    const double y_le = pts[i_le].second / chord;
    for ( auto& pt : pts )
    {
        pt.first = ( pt.first - xmin ) / chord;
        pt.second = pt.second / chord - y_le;
    }
    return true;
}

double LinInterp( const std::vector<std::pair<double, double>>& surf, double xq )
{
    if ( surf.empty() ) return 0.0;
    if ( xq <= surf.front().first ) return surf.front().second;
    if ( xq >= surf.back().first ) return surf.back().second;
    size_t lo = 0, hi = surf.size() - 1;
    while ( hi - lo > 1 )
    {
        const size_t mid = ( lo + hi ) / 2;
        if ( surf[mid].first <= xq ) lo = mid;
        else hi = mid;
    }
    const double dx = surf[hi].first - surf[lo].first;
    if ( dx <= 1e-12 ) return surf[lo].second;
    const double t = ( xq - surf[lo].first ) / dx;
    return surf[lo].second + t * ( surf[hi].second - surf[lo].second );
}

void SplitSurfaces( const std::vector<std::pair<double, double>>& pts,
                    std::vector<std::pair<double, double>>& up,
                    std::vector<std::pair<double, double>>& lo )
{
    up.clear();
    lo.clear();
    if ( pts.size() < 6 ) return;
    size_t i_le = 0;
    for ( size_t i = 1; i < pts.size(); ++i )
    {
        if ( pts[i].first < pts[i_le].first ) i_le = i;
    }
    for ( int i = static_cast<int>( i_le ); i >= 0; --i )
    {
        up.push_back( pts[static_cast<size_t>( i )] );
    }
    for ( size_t i = i_le; i < pts.size(); ++i )
    {
        lo.push_back( pts[i] );
    }
    auto clean = []( std::vector<std::pair<double, double>>& s )
    {
        std::sort( s.begin(), s.end(), []( const auto& a, const auto& b ) { return a.first < b.first; } );
        std::vector<std::pair<double, double>> out;
        for ( const auto& p : s )
        {
            if ( out.empty() || p.first > out.back().first + 1e-7 ) out.push_back( p );
        }
        s.swap( out );
    };
    clean( up );
    clean( lo );
}

void ComputeAirfoilMetrics( const std::vector<std::pair<double, double>>& pts,
                            double& max_t, double& max_tx, double& max_c, double& max_cx, double& te_gap )
{
    max_t = 0.0; max_tx = 0.30; max_c = 0.0; max_cx = 0.40; te_gap = 0.0;
    std::vector<std::pair<double, double>> up, lo;
    SplitSurfaces( pts, up, lo );
    if ( up.size() < 3 || lo.size() < 3 ) return;
    const int N = 101;
    for ( int i = 0; i < N; ++i )
    {
        const double x = static_cast<double>( i ) / ( N - 1 );
        const double yu = LinInterp( up, x );
        const double yl = LinInterp( lo, x );
        const double t = yu - yl;
        const double c = 0.5 * ( yu + yl );
        if ( t > max_t ) { max_t = t; max_tx = x; }
        if ( std::fabs( c ) > std::fabs( max_c ) ) { max_c = c; max_cx = x; }
        if ( i == N - 1 ) te_gap = std::fabs( yu - yl );
    }
}

std::string ClassifyAirfoilFamily( const std::string& name, const std::string& desc )
{
    const std::string n = LowerStr( name );
    const std::string d = LowerStr( desc );
    if ( n.find( "naca" ) != std::string::npos || d.find( "naca" ) != std::string::npos ) return "naca";
    if ( n.rfind( "fx", 0 ) == 0 || d.find( "wortmann" ) != std::string::npos ) return "wortmann_fx";
    if ( n.rfind( "goe", 0 ) == 0 || d.find( "gotting" ) != std::string::npos ) return "goe";
    if ( n.rfind( "hq", 0 ) == 0 ) return "hq";
    if ( n.rfind( "mh", 0 ) == 0 ) return "mh";
    if ( d.find( "eppler" ) != std::string::npos || ( n.size() >= 2 && n[0] == 'e' && std::isdigit( static_cast<unsigned char>( n[1] ) ) ) )
        return "eppler";
    if ( n.rfind( "ag", 0 ) == 0 || n.rfind( "sd", 0 ) == 0 || n.rfind( "s", 0 ) == 0 ||
         d.find( "selig" ) != std::string::npos || d.find( "drela" ) != std::string::npos )
        return "selig_drela_ag";
    if ( n.rfind( "du", 0 ) == 0 || n.find( "nrel" ) != std::string::npos || d.find( "delft" ) != std::string::npos )
        return "du_nrel";
    if ( n.find( "rotor" ) != std::string::npos || d.find( "rotor" ) != std::string::npos ||
         d.find( "propeller" ) != std::string::npos )
        return "rotor";
    return "other";
}

// ---------------------------------------------------------------------------
// 向心 Catmull-Rom 样条曲线加密平滑（alpha=0.5，保形插值、无尖点、无过冲）
// 用于将 UIUC 稀疏 .dat 折线（中位数 61 点，最少 24 点）与修型轮廓重建为亚像素级光顺曲线
// ---------------------------------------------------------------------------
std::vector<std::pair<double, double>> DedupeAirfoilChain( const std::vector<std::pair<double, double>>& pts )
{
    std::vector<std::pair<double, double>> out;
    out.reserve( pts.size() );
    for ( const auto& p : pts )
    {
        if ( !std::isfinite( p.first ) || !std::isfinite( p.second ) ) continue;
        if ( out.empty() )
        {
            out.push_back( p );
            continue;
        }
        const double dx = p.first - out.back().first;
        const double dy = p.second - out.back().second;
        if ( std::hypot( dx, dy ) > 1e-6 )
        {
            out.push_back( p );
        }
    }
    return out;
}

std::pair<double, double> EvalCentripetalCR( const std::pair<double, double>& p0,
                                             const std::pair<double, double>& p1,
                                             const std::pair<double, double>& p2,
                                             const std::pair<double, double>& p3,
                                             double u )
{
    auto knot_dt = []( const std::pair<double, double>& a, const std::pair<double, double>& b ) -> double
    {
        const double dx = b.first - a.first;
        const double dy = b.second - a.second;
        return std::max( 1e-4, std::pow( dx * dx + dy * dy, 0.25 ) );
    };
    const double t0 = 0.0;
    const double t1 = t0 + knot_dt( p0, p1 );
    const double t2 = t1 + knot_dt( p1, p2 );
    const double t3 = t2 + knot_dt( p2, p3 );
    const double t = t1 + u * ( t2 - t1 );
    auto lerp_pt = []( const std::pair<double, double>& a, const std::pair<double, double>& b,
                       double ta, double tb, double tt ) -> std::pair<double, double>
    {
        const double d = std::max( 1e-9, tb - ta );
        const double w = ( tt - ta ) / d;
        return { a.first + ( b.first - a.first ) * w, a.second + ( b.second - a.second ) * w };
    };
    const auto a1 = lerp_pt( p0, p1, t0, t1, t );
    const auto a2 = lerp_pt( p1, p2, t1, t2, t );
    const auto a3 = lerp_pt( p2, p3, t2, t3, t );
    const auto b1 = lerp_pt( a1, a2, t0, t2, t );
    const auto b2 = lerp_pt( a2, a3, t1, t3, t );
    return lerp_pt( b1, b2, t1, t2, t );
}

std::vector<std::pair<double, double>> SmoothAirfoilChain( const std::vector<std::pair<double, double>>& raw_chain,
                                                           double px_scale )
{
    const auto pts = DedupeAirfoilChain( raw_chain );
    const size_t n = pts.size();
    if ( n < 3 ) return pts;

    const double sc = std::max( 60.0, px_scale );
    std::vector<std::pair<double, double>> out;
    out.reserve( n * 6 );
    out.push_back( pts[0] );

    for ( size_t i = 0; i + 1 < n; ++i )
    {
        const auto& p1 = pts[i];
        const auto& p2 = pts[i + 1];
        const double seg_len = std::hypot( p2.first - p1.first, p2.second - p1.second );
        // 极端异常跳变段（如残缺坐标文件内部断档）保持直线，防止样条大幅拱出
        if ( seg_len > 0.35 )
        {
            out.push_back( p2 );
            continue;
        }
        const auto p0 = ( i > 0 && std::hypot( p1.first - pts[i - 1].first, p1.second - pts[i - 1].second ) <= 0.35 )
                            ? pts[i - 1]
                            : std::make_pair( 2.0 * p1.first - p2.first, 2.0 * p1.second - p2.second );
        const auto p3 = ( i + 2 < n && std::hypot( pts[i + 2].first - p2.first, pts[i + 2].second - p2.second ) <= 0.35 )
                            ? pts[i + 2]
                            : std::make_pair( 2.0 * p2.first - p1.first, 2.0 * p2.second - p1.second );

        const bool near_le = ( p1.first < 0.10 || p2.first < 0.10 );
        const double target_px = near_le ? 1.0 : 1.5;
        const int min_sub = near_le ? 4 : 2;
        int steps = static_cast<int>( std::ceil( seg_len * sc / target_px ) );
        steps = std::max( min_sub, std::min( 24, steps ) );

        for ( int s = 1; s < steps; ++s )
        {
            out.push_back( EvalCentripetalCR( p0, p1, p2, p3, static_cast<double>( s ) / steps ) );
        }
        out.push_back( p2 );
    }
    return out;
}

std::vector<std::pair<double, double>> SmoothAirfoilLoop( const std::vector<std::pair<double, double>>& pts,
                                                          const std::vector<size_t>& split_indices,
                                                          double px_scale )
{
    if ( pts.size() < 4 ) return pts;
    if ( split_indices.empty() ) return SmoothAirfoilChain( pts, px_scale );

    std::vector<size_t> cuts;
    cuts.reserve( split_indices.size() + 2 );
    cuts.push_back( 0 );
    for ( size_t idx : split_indices )
    {
        if ( idx > 0 && idx + 1 < pts.size() ) cuts.push_back( idx );
    }
    cuts.push_back( pts.size() - 1 );
    std::sort( cuts.begin(), cuts.end() );
    cuts.erase( std::unique( cuts.begin(), cuts.end() ), cuts.end() );

    std::vector<std::pair<double, double>> out;
    out.reserve( pts.size() * 5 );
    for ( size_t k = 0; k + 1 < cuts.size(); ++k )
    {
        const size_t a = cuts[k];
        const size_t b = cuts[k + 1];
        if ( b <= a ) continue;
        std::vector<std::pair<double, double>> sub( pts.begin() + static_cast<ptrdiff_t>( a ),
                                                    pts.begin() + static_cast<ptrdiff_t>( b + 1 ) );
        auto sm = SmoothAirfoilChain( sub, px_scale );
        for ( size_t j = ( k == 0 ? 0 : 1 ); j < sm.size(); ++j )
        {
            out.push_back( sm[j] );
        }
    }
    return out;
}

} // namespace

namespace
{

struct GdiPlusGuard
{
    ULONG_PTR token = 0;
    bool started = false;

    GdiPlusGuard()
    {
        Gdiplus::GdiplusStartupInput input;
        if ( Gdiplus::GdiplusStartup( &token, &input, nullptr ) == Gdiplus::Ok )
        {
            started = true;
        }
    }

    ~GdiPlusGuard()
    {
        if ( started )
        {
            Gdiplus::GdiplusShutdown( token );
            started = false;
        }
    }
};

void EnsureGdiPlusStarted()
{
    static GdiPlusGuard s_guard;
    (void)s_guard;
}

// 2x 超采样离屏 GDI+ 抗锯齿画布：支持真 RGBA 半透明混合、亚像素平滑曲线与渐变填充，
// 最后通过 2x2 盒式滤波下采样输出至 FLTK 双缓冲窗口，彻底消除锯齿与闪烁。
class AaCanvas2x
{
public:
    int lw = 0, lh = 0;
    int pw = 0, ph = 0;
    HDC mem_dc = nullptr;
    HBITMAP dib = nullptr;
    HGDIOBJ old_bmp = nullptr;
    std::uint8_t* bits = nullptr;
    Gdiplus::Graphics* gfx = nullptr;
    std::vector<uchar> rgb_buf;
    std::vector<uchar> hi_rgb_buf;

    AaCanvas2x( const AaCanvas2x& ) = delete;
    AaCanvas2x& operator=( const AaCanvas2x& ) = delete;

    AaCanvas2x( int logical_w, int logical_h )
        : lw( std::max( 8, logical_w ) ), lh( std::max( 8, logical_h ) )
    {
        EnsureGdiPlusStarted();
        pw = lw * 2;
        ph = lh * 2;

        BITMAPINFO bmi{};
        bmi.bmiHeader.biSize = sizeof( BITMAPINFOHEADER );
        bmi.bmiHeader.biWidth = pw;
        bmi.bmiHeader.biHeight = -ph; // top-down
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;

        HDC screen_dc = GetDC( nullptr );
        mem_dc = CreateCompatibleDC( screen_dc );
        ReleaseDC( nullptr, screen_dc );
        if ( mem_dc )
        {
            void* pv = nullptr;
            dib = CreateDIBSection( mem_dc, &bmi, DIB_RGB_COLORS, &pv, nullptr, 0 );
            bits = static_cast<std::uint8_t*>( pv );
            if ( dib && bits )
            {
                old_bmp = SelectObject( mem_dc, dib );
                gfx = new Gdiplus::Graphics( mem_dc );
                gfx->SetSmoothingMode( Gdiplus::SmoothingModeHighQuality );
                gfx->SetPixelOffsetMode( Gdiplus::PixelOffsetModeHighQuality );
                gfx->SetCompositingQuality( Gdiplus::CompositingQualityHighQuality );
                gfx->ScaleTransform( 2.0f, 2.0f );
            }
        }
    }

    ~AaCanvas2x()
    {
        delete gfx;
        gfx = nullptr;
        if ( mem_dc )
        {
            if ( old_bmp ) SelectObject( mem_dc, old_bmp );
            if ( dib ) DeleteObject( dib );
            DeleteDC( mem_dc );
        }
    }

    bool Valid() const
    {
        return gfx != nullptr && bits != nullptr && gfx->GetLastStatus() == Gdiplus::Ok;
    }

    void FillVGrad( float x, float y, float w, float h, Gdiplus::Color top_c, Gdiplus::Color bot_c )
    {
        if ( !gfx ) return;
        Gdiplus::LinearGradientBrush br(
            Gdiplus::PointF( x, y - 0.5f ),
            Gdiplus::PointF( x, y + h + 0.5f ),
            top_c, bot_c );
        gfx->FillRectangle( &br, x, y, w, h );
    }

    void FillRect( float x, float y, float w, float h, Gdiplus::Color c )
    {
        if ( !gfx ) return;
        Gdiplus::SolidBrush br( c );
        gfx->FillRectangle( &br, x, y, w, h );
    }

    void StrokeRect( float x, float y, float w, float h, Gdiplus::Color c, float width = 1.0f )
    {
        if ( !gfx ) return;
        Gdiplus::Pen pen( c, width );
        gfx->DrawRectangle( &pen, x, y, w, h );
    }

    void Line( float x1, float y1, float x2, float y2, Gdiplus::Color c, float width = 1.0f,
               bool dashed = false, float dash_len = 4.0f, float gap_len = 3.0f )
    {
        if ( !gfx ) return;
        Gdiplus::Pen pen( c, width );
        pen.SetLineCap( Gdiplus::LineCapRound, Gdiplus::LineCapRound, Gdiplus::DashCapRound );
        if ( dashed )
        {
            const Gdiplus::REAL pat[2] = { dash_len / std::max( 0.5f, width ), gap_len / std::max( 0.5f, width ) };
            pen.SetDashPattern( pat, 2 );
        }
        gfx->DrawLine( &pen, x1, y1, x2, y2 );
    }

    void PolyRaw( const Gdiplus::PointF* pts, INT count, Gdiplus::Color fill_c,
                  Gdiplus::Color edge_c, float edge_w = 1.0f )
    {
        if ( !gfx || !pts || count < 3 ) return;
        if ( fill_c.GetA() > 0 )
        {
            Gdiplus::SolidBrush br( fill_c );
            gfx->FillPolygon( &br, pts, count );
        }
        if ( edge_c.GetA() > 0 && edge_w > 0.0f )
        {
            Gdiplus::Pen pen( edge_c, edge_w );
            pen.SetLineJoin( Gdiplus::LineJoinRound );
            gfx->DrawPolygon( &pen, pts, count );
        }
    }

    void Poly( const std::vector<Gdiplus::PointF>& pts, Gdiplus::Color fill_c,
               Gdiplus::Color edge_c, float edge_w = 1.0f )
    {
        PolyRaw( pts.data(), static_cast<INT>( pts.size() ), fill_c, edge_c, edge_w );
    }

    void PolyHGrad( const std::vector<Gdiplus::PointF>& pts, float x_left, float x_right,
                    Gdiplus::Color left_c, Gdiplus::Color mid_c, Gdiplus::Color right_c,
                    Gdiplus::Color edge_c, float edge_w = 1.0f )
    {
        if ( !gfx || pts.size() < 3 ) return;
        const float span = std::max( 2.0f, x_right - x_left );
        Gdiplus::LinearGradientBrush br(
            Gdiplus::PointF( x_left - 0.5f, 0.0f ),
            Gdiplus::PointF( x_left + span + 0.5f, 0.0f ),
            left_c, right_c );
        const Gdiplus::Color cols[3] = { left_c, mid_c, right_c };
        const Gdiplus::REAL pos[3] = { 0.0f, 0.42f, 1.0f };
        br.SetInterpolationColors( cols, pos, 3 );
        gfx->FillPolygon( &br, pts.data(), static_cast<INT>( pts.size() ) );
        if ( edge_c.GetA() > 0 && edge_w > 0.0f )
        {
            Gdiplus::Pen pen( edge_c, edge_w );
            pen.SetLineJoin( Gdiplus::LineJoinRound );
            gfx->DrawPolygon( &pen, pts.data(), static_cast<INT>( pts.size() ) );
        }
    }

    void PolyVGrad( const std::vector<Gdiplus::PointF>& pts, float y_top, float y_bot,
                    Gdiplus::Color top_c, Gdiplus::Color mid_c, Gdiplus::Color bot_c,
                    Gdiplus::Color edge_c, float edge_w = 1.0f )
    {
        if ( !gfx || pts.size() < 3 ) return;
        const float span = std::max( 2.0f, y_bot - y_top );
        Gdiplus::LinearGradientBrush br(
            Gdiplus::PointF( 0.0f, y_top - 0.5f ),
            Gdiplus::PointF( 0.0f, y_top + span + 0.5f ),
            top_c, bot_c );
        const Gdiplus::Color cols[3] = { top_c, mid_c, bot_c };
        const Gdiplus::REAL pos[3] = { 0.0f, 0.38f, 1.0f };
        br.SetInterpolationColors( cols, pos, 3 );
        gfx->FillPolygon( &br, pts.data(), static_cast<INT>( pts.size() ) );
        if ( edge_c.GetA() > 0 && edge_w > 0.0f )
        {
            Gdiplus::Pen pen( edge_c, edge_w );
            pen.SetLineJoin( Gdiplus::LineJoinRound );
            gfx->DrawPolygon( &pen, pts.data(), static_cast<INT>( pts.size() ) );
        }
    }

    void Polyline( const std::vector<Gdiplus::PointF>& pts, Gdiplus::Color c, float width = 1.0f,
                   bool closed = false, bool dashed = false )
    {
        if ( !gfx || pts.size() < 2 ) return;
        Gdiplus::Pen pen( c, width );
        pen.SetLineJoin( Gdiplus::LineJoinRound );
        pen.SetLineCap( Gdiplus::LineCapRound, Gdiplus::LineCapRound, Gdiplus::DashCapRound );
        if ( dashed )
        {
            const Gdiplus::REAL pat[2] = { 3.5f, 2.5f };
            pen.SetDashPattern( pat, 2 );
        }
        if ( closed && pts.size() >= 3 )
            gfx->DrawPolygon( &pen, pts.data(), static_cast<INT>( pts.size() ) );
        else
            gfx->DrawLines( &pen, pts.data(), static_cast<INT>( pts.size() ) );
    }

    void Circle( float cx, float cy, float r, Gdiplus::Color fill_c,
                 Gdiplus::Color edge_c = Gdiplus::Color( 0, 0, 0, 0 ), float edge_w = 1.0f )
    {
        if ( !gfx || r <= 0.0f ) return;
        if ( fill_c.GetA() > 0 )
        {
            Gdiplus::SolidBrush br( fill_c );
            gfx->FillEllipse( &br, cx - r, cy - r, 2.0f * r, 2.0f * r );
        }
        if ( edge_c.GetA() > 0 && edge_w > 0.0f )
        {
            Gdiplus::Pen pen( edge_c, edge_w );
            gfx->DrawEllipse( &pen, cx - r, cy - r, 2.0f * r, 2.0f * r );
        }
    }

    void Ellipse( float cx, float cy, float rx, float ry, Gdiplus::Color fill_c,
                  Gdiplus::Color edge_c = Gdiplus::Color( 0, 0, 0, 0 ), float edge_w = 1.0f,
                  bool dashed = false )
    {
        if ( !gfx || rx <= 0.0f || ry <= 0.0f ) return;
        if ( fill_c.GetA() > 0 )
        {
            Gdiplus::SolidBrush br( fill_c );
            gfx->FillEllipse( &br, cx - rx, cy - ry, 2.0f * rx, 2.0f * ry );
        }
        if ( edge_c.GetA() > 0 && edge_w > 0.0f )
        {
            Gdiplus::Pen pen( edge_c, edge_w );
            if ( dashed )
            {
                const Gdiplus::REAL pat[2] = { 3.0f, 2.5f };
                pen.SetDashPattern( pat, 2 );
            }
            gfx->DrawEllipse( &pen, cx - rx, cy - ry, 2.0f * rx, 2.0f * ry );
        }
    }

    void BlitToFltk( int dst_x, int dst_y )
    {
        if ( !gfx || !bits ) return;
        gfx->Flush( Gdiplus::FlushIntentionSync );
        const size_t need = static_cast<size_t>( lw ) * static_cast<size_t>( lh ) * 3;
        if ( rgb_buf.size() != need ) rgb_buf.resize( need );
        const int stride = pw * 4;
        for ( int y = 0; y < lh; ++y )
        {
            const std::uint8_t* row0 = bits + ( 2 * y ) * stride;
            const std::uint8_t* row1 = bits + ( 2 * y + 1 ) * stride;
            uchar* dst = rgb_buf.data() + static_cast<size_t>( y ) * static_cast<size_t>( lw ) * 3;
            for ( int x = 0; x < lw; ++x )
            {
                const int x0 = ( 2 * x ) * 4;
                const int x1 = ( 2 * x + 1 ) * 4;
                const int b = ( row0[x0 + 0] + row0[x1 + 0] + row1[x0 + 0] + row1[x1 + 0] + 2 ) >> 2;
                const int g = ( row0[x0 + 1] + row0[x1 + 1] + row1[x0 + 1] + row1[x1 + 1] + 2 ) >> 2;
                const int r = ( row0[x0 + 2] + row0[x1 + 2] + row1[x0 + 2] + row1[x1 + 2] + 2 ) >> 2;
                dst[3 * x + 0] = static_cast<uchar>( r );
                dst[3 * x + 1] = static_cast<uchar>( g );
                dst[3 * x + 2] = static_cast<uchar>( b );
            }
        }
        fl_draw_image( rgb_buf.data(), dst_x, dst_y, lw, lh, 3 );
    }

    // HiDPI 原生分辨率直出：在 125%/150%/200% Windows 缩放下避免先降到 1x 再被 FLTK 放大发虚
    void BlitHiDpiToFltk( int dst_x, int dst_y )
    {
        if ( !gfx || !bits ) return;
        const float dpi_s = ( fl_graphics_driver != nullptr ) ? fl_graphics_driver->scale() : 1.0f;
        if ( dpi_s <= 1.02f )
        {
            BlitToFltk( dst_x, dst_y );
            return;
        }
        gfx->Flush( Gdiplus::FlushIntentionSync );
        const size_t need = static_cast<size_t>( pw ) * static_cast<size_t>( ph ) * 3;
        if ( hi_rgb_buf.size() != need ) hi_rgb_buf.resize( need );
        const int stride = pw * 4;
        for ( int y = 0; y < ph; ++y )
        {
            const std::uint8_t* row = bits + y * stride;
            uchar* dst = hi_rgb_buf.data() + static_cast<size_t>( y ) * static_cast<size_t>( pw ) * 3;
            for ( int x = 0; x < pw; ++x )
            {
                const int sx = x * 4;
                dst[3 * x + 0] = row[sx + 2];
                dst[3 * x + 1] = row[sx + 1];
                dst[3 * x + 2] = row[sx + 0];
            }
        }
        Fl_RGB_Image img( hi_rgb_buf.data(), pw, ph, 3 );
        img.scale( lw, lh, 0, 1 );
        img.draw( dst_x, dst_y );
    }
};

// 机身圆滑外形曲线：von Karman 尖拱鼻锥 + 等截面载荷舱 + Hermite 收尾段
void EvalFuselageStation( double u, double R, bool is_jet,
                          double& half_w, double& z_top, double& z_bot )
{
    const double uu = std::max( 0.0, std::min( 1.0, u ) );
    double rad = R;
    double z_center = 0.0;
    if ( uu < 0.24 )
    {
        const double s = uu / 0.24;
        rad = R * std::pow( std::sin( 0.5 * kPi * s ), 0.66 );
        // 机头微下倾以保证良好视野与流线型
        z_center = -0.14 * R * ( 1.0 - s ) * ( 1.0 - s );
    }
    else if ( uu > 0.64 )
    {
        const double s = ( uu - 0.64 ) / 0.36;
        const double h = s * s * ( 3.0 - 2.0 * s );
        const double end_r = is_jet ? 0.38 : 0.20;
        rad = R * ( 1.0 - ( 1.0 - end_r ) * h );
        // 尾梁腹部上翘（擦尾角裕度）
        z_center = 0.22 * R * h;
    }

    half_w = rad;
    z_bot = z_center - 0.92 * rad;
    z_top = z_center + 0.95 * rad;

    // 座舱/光电载荷整流罩流线隆起 (u in 0.13 .. 0.39)
    if ( uu > 0.13 && uu < 0.39 )
    {
        const double sc = std::sin( kPi * ( uu - 0.13 ) / 0.26 );
        z_top += 0.36 * R * sc * sc;
    }
}

} // namespace

// ===========================================================================
// 自定义原生 FLTK 2D 实时预览画布：1. 整机高精度三视图 / 俯视平面工程布局预览（GDI+ 2x 抗锯齿）
// ===========================================================================
class AircraftPreviewWidget : public Fl_Widget
{
public:
    AircraftPreviewWidget( int X, int Y, int W, int H ) : Fl_Widget( X, Y, W, H ) {}

    std::string config = "conventional";
    std::string engine = "electric";
    bool fuselage_enabled = true;
    bool twin_vtail = false;
    bool winglet_enabled = false;
    bool fw_vtail_enabled = false;
    bool three_view_mode = true; // true = 俯视+侧视+正视三视图（默认），点击右上角切换全幅俯视图
    double span_m = 4.0;
    double chord_m = 0.50;
    double taper = 0.60;
    double sweep_deg = 5.0;
    double dihedral_deg = 3.0;
    double tail_dihedral_deg = 38.0;
    double winglet_scale = 1.0;
    double fuse_len_m = 2.8;
    double fuse_dia_m = 0.30;
    double vh = 0.55;
    double vv = 0.04;
    double canard_scale = 1.0;
    double tandem_scale = 1.0;
    double cg_pct_mac = 25.0;
    double np_pct_mac = 35.0;
    std::unique_ptr<AaCanvas2x> m_Canvas;

    int handle( int event ) override
    {
        if ( event == FL_PUSH && Fl::event_button() == FL_LEFT_MOUSE )
        {
            three_view_mode = !three_view_mode;
            redraw();
            return 1;
        }
        return Fl_Widget::handle( event );
    }

    void draw() override
    {
        fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), fl_rgb_color( 241, 245, 249 ) );
        const int ix = x() + 2, iy = y() + 2, iw = w() - 4, ih = h() - 4;
        if ( iw < 40 || ih < 40 ) return;
        fl_push_clip( ix, iy, iw, ih );

        const double b = std::max( 0.5, span_m );
        const double c_mean = std::max( 0.08, chord_m );
        const double tr = std::max( 0.22, std::min( 1.0, taper ) );
        const double cr = 2.0 * c_mean / ( 1.0 + tr );
        const double ct = cr * tr;
        const double c_mac = ( 2.0 / 3.0 ) * cr * ( 1.0 + tr + tr * tr ) / ( 1.0 + tr );
        const double y_mac = ( b / 6.0 ) * ( 1.0 + 2.0 * tr ) / ( 1.0 + tr );
        const double eta_mac = std::min( 1.0, y_mac / std::max( 0.5 * b, 1e-6 ) );
        const double sw_rad = sweep_deg * kPi / 180.0;
        const double dih_rad = dihedral_deg * kPi / 180.0;

        const bool is_fw = ( config == "flying_wing" );
        const bool is_vtail = ( config == "vtail" );
        const bool is_canard = ( config == "canard" );
        const bool is_tandem = ( config == "tandem" );
        const bool is_jet = ( engine == "turbojet" );
        const bool has_body = fuselage_enabled;
        const bool has_bwb_pod = ( is_fw && !fuselage_enabled );

        const double L = is_fw
            ? ( fuselage_enabled ? std::max( fuse_len_m, cr * 1.04 ) : cr * 1.14 )
            : std::max( fuse_len_m, cr * 1.55 );
        const double D = is_fw && !fuselage_enabled
            ? std::max( 0.14 * cr, 0.055 * b )
            : std::max( 0.07, fuse_dia_m );
        const double R = 0.5 * D;

        // 机翼前缘纵向基准站位 x (0=机头顶点, +x 向后至机尾 L)
        double x_wing_le = 0.26 * L;
        if ( is_fw )
        {
            if ( fuselage_enabled )
            {
                const double excess = std::max( 0.0, L - cr );
                x_wing_le = 0.62 * excess;
            }
            else
            {
                x_wing_le = 0.10 * cr;
            }
        }
        else if ( is_canard ) x_wing_le = 0.49 * L;
        else if ( is_tandem ) x_wing_le = 0.17 * L;

        auto wing_le_at = [&]( double xle0, double span, double rc, double tc, double sw_d, double eta )
        {
            const double c_loc = rc + ( tc - rc ) * eta;
            const double x_qc = xle0 + 0.25 * rc + ( eta * 0.5 * span ) * std::tan( sw_d * kPi / 180.0 );
            return x_qc - 0.25 * c_loc;
        };

        const double hs = 0.5 * b;
        const double x_tip_le = wing_le_at( x_wing_le, b, cr, ct, sweep_deg, 1.0 );
        const double x_mac_le = wing_le_at( x_wing_le, b, cr, ct, sweep_deg, eta_mac );
        const double x_cg = x_mac_le + ( cg_pct_mac / 100.0 ) * c_mac;
        const double x_np = x_mac_le + ( np_pct_mac / 100.0 ) * c_mac;

        // 尾翼 / 鸭翼 / 串列后翼参数解算（与 Vh / Vv / 上反角实时联动）
        const double S_wing = 0.5 * ( cr + ct ) * b;
        double h_span = 0.0, h_root = 0.0, h_tip = 0.0, x_ht = 0.0, h_sweep = 12.0;
        double v_height = 0.0, v_root = 0.0, v_tip = 0.0, x_vt = 0.0;
        const double vtail_sgn = ( tail_dihedral_deg < 0.0 ) ? -1.0 : 1.0;
        const double vtail_rad = ClampD( std::fabs( tail_dihedral_deg ), 18.0, 62.0 ) * kPi / 180.0;

        if ( config == "conventional" || is_vtail )
        {
            const double arm = std::max( 0.30 * L, L * 0.88 - ( x_mac_le + 0.25 * c_mac ) );
            const double sh = std::max( 0.10 * S_wing, std::min( 0.48 * S_wing, std::max( 0.18, vh ) * S_wing * c_mac / arm ) );
            const double sv = std::max( 0.04 * S_wing, std::min( 0.24 * S_wing, std::max( 0.012, vv ) * S_wing * b / arm ) );
            if ( is_vtail )
            {
                const double s_tot = sh + sv;
                const double b_true = std::sqrt( 3.6 * s_tot );
                h_span = std::max( 0.18 * b, b_true * std::cos( vtail_rad ) );
                v_height = 0.5 * b_true * std::sin( vtail_rad );
                h_root = 2.0 * s_tot / ( b_true * 1.52 );
                h_tip = 0.52 * h_root;
                h_sweep = 18.0;
                x_ht = std::max( x_wing_le + cr * 0.95, L - h_root * 1.08 );
                x_vt = x_ht;
            }
            else
            {
                h_span = std::max( 0.22 * b, std::sqrt( 3.8 * sh ) );
                h_root = 2.0 * sh / ( h_span * 1.55 );
                h_tip = 0.55 * h_root;
                h_sweep = 12.0;
                x_ht = std::max( x_wing_le + cr * 0.92, L - h_root * 1.08 );
                const double sv_each = twin_vtail ? ( 0.58 * sv ) : sv;
                v_height = std::max( 0.55 * D, std::sqrt( 1.65 * sv_each ) );
                v_root = 2.0 * sv_each / ( v_height * 1.52 );
                v_tip = 0.52 * v_root;
                x_vt = L - v_root * 1.05;
            }
        }
        else if ( is_canard )
        {
            const double sc = S_wing * 0.18 * std::max( 0.45, std::min( 2.0, canard_scale ) );
            h_span = std::min( 0.62 * b, std::sqrt( 4.5 * sc ) );
            h_root = 2.0 * sc / ( h_span * 1.55 );
            h_tip = 0.55 * h_root;
            h_sweep = 10.0;
            x_ht = 0.08 * L;
            const double arm = std::max( 0.25 * L, L * 0.90 - x_cg );
            const double sv = std::max( 0.045 * S_wing, std::min( 0.22 * S_wing, std::max( 0.015, vv ) * S_wing * b / arm ) );
            v_height = std::max( 0.55 * D, std::sqrt( 1.60 * sv ) );
            v_root = 2.0 * sv / ( v_height * 1.50 );
            v_tip = 0.50 * v_root;
            x_vt = L - v_root * 1.04;
        }
        else if ( is_tandem )
        {
            const double sr = S_wing * 0.88 * std::max( 0.55, std::min( 1.6, tandem_scale ) );
            h_span = std::min( 1.04 * b, b * 0.94 * std::sqrt( std::max( 0.55, tandem_scale ) ) );
            h_root = 2.0 * sr / ( h_span * ( 1.0 + tr ) );
            h_tip = h_root * tr;
            h_sweep = sweep_deg;
            x_ht = std::max( x_wing_le + cr * 1.12, 0.63 * L );
            const double sv = std::max( 0.05 * S_wing, std::min( 0.20 * S_wing, std::max( 0.015, vv ) * S_wing * 2.2 ) );
            v_height = std::max( 0.55 * D, std::sqrt( 1.55 * sv ) );
            v_root = 2.0 * sv / ( v_height * 1.50 );
            v_tip = 0.50 * v_root;
            x_vt = L - v_root * 1.03;
        }
        else if ( is_fw && fw_vtail_enabled )
        {
            v_height = 0.12 * b;
            v_root = 0.48 * cr;
            v_tip = 0.48 * v_root;
            x_vt = x_wing_le + 0.56 * cr;
        }

        const bool has_winglet = winglet_enabled || is_fw;
        const double wl_h = has_winglet ? ( 0.085 * b * std::max( 0.4, std::min( 2.2, winglet_scale ) ) ) : 0.0;
        const double wl_cant = 72.0 * kPi / 180.0;
        const double wl_dy = wl_h * std::cos( wl_cant );
        const double wl_dz = wl_h * std::sin( wl_cant );

        // 纵向与横向包围盒
        const double x_min_m = 0.0;
        double x_max_m = std::max( { L, x_wing_le + cr, x_tip_le + ct } );
        if ( h_span > 0.0 )
        {
            const double x_ht_tip = wing_le_at( x_ht, h_span, h_root, h_tip, h_sweep, 1.0 );
            x_max_m = std::max( { x_max_m, x_ht + h_root, x_ht_tip + h_tip } );
        }
        if ( v_height > 0.0 && !is_vtail ) x_max_m = std::max( x_max_m, x_vt + v_root + 0.25 * v_height );
        const double total_len_m = std::max( 0.4, x_max_m - x_min_m );
        const double total_span_m = b + 2.0 * wl_dy;

        if ( !m_Canvas || m_Canvas->lw != iw || m_Canvas->lh != ih )
        {
            m_Canvas = std::make_unique<AaCanvas2x>( iw, ih );
        }
        AaCanvas2x& cv = *m_Canvas;
        if ( cv.Valid() )
        {
            // 工程蓝图渐变底色 + 双级精密网格
            cv.FillVGrad( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( ih ),
                          Gdiplus::Color( 255, 248, 251, 255 ),
                          Gdiplus::Color( 255, 238, 244, 251 ) );

            const int top_h = 18;
            const int split_x = three_view_mode ? static_cast<int>( std::round( iw * 0.60 ) ) : iw;

            for ( int gx = 12; gx < iw; gx += 12 )
            {
                const bool maj = ( ( gx % 48 ) == 0 );
                cv.Line( static_cast<float>( gx ), static_cast<float>( top_h ),
                         static_cast<float>( gx ), static_cast<float>( ih ),
                         maj ? Gdiplus::Color( 165, 203, 213, 225 ) : Gdiplus::Color( 110, 226, 232, 240 ),
                         maj ? 0.9f : 0.6f );
            }
            for ( int gy = top_h + 12; gy < ih; gy += 12 )
            {
                const bool maj = ( ( ( gy - top_h ) % 48 ) == 0 );
                cv.Line( 0.0f, static_cast<float>( gy ), static_cast<float>( iw ), static_cast<float>( gy ),
                         maj ? Gdiplus::Color( 165, 203, 213, 225 ) : Gdiplus::Color( 110, 226, 232, 240 ),
                         maj ? 0.9f : 0.6f );
            }

            // 顶栏毛玻璃标题条
            cv.FillRect( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( top_h ),
                         Gdiplus::Color( 220, 226, 235, 246 ) );
            cv.Line( 0.0f, static_cast<float>( top_h ), static_cast<float>( iw ), static_cast<float>( top_h ),
                     Gdiplus::Color( 255, 186, 201, 220 ), 1.0f );

            // =================================================================
            // 视图 A：俯视平面图（机头朝上，翼展水平铺满左窗格/全窗格，利用率提升 50%+）
            // =================================================================
            {
                const float px0 = 6.0f, py0 = static_cast<float>( top_h + 5 );
                const float pw_pane = static_cast<float>( split_x ) - 12.0f;
                const float ph_pane = static_cast<float>( ih - top_h - 22 ); // 底部留翼展尺寸标注线
                const float sc = std::max( 1.0f, std::min( ( pw_pane - 14.0f ) / static_cast<float>( std::max( 0.5, total_span_m ) ),
                                                           ( ph_pane - 10.0f ) / static_cast<float>( std::max( 0.4, total_len_m ) ) ) );
                const float cx_t = px0 + 0.5f * pw_pane;
                const float y_nose = py0 + 0.5f * ( ph_pane - static_cast<float>( total_len_m ) * sc )
                                   - static_cast<float>( x_min_m ) * sc;

                auto tx = [&]( double ym ) -> float { return cx_t + static_cast<float>( ym ) * sc; };
                auto ty = [&]( double xm ) -> float { return y_nose + static_cast<float>( xm ) * sc; };

                // 对称中心点划线
                cv.Line( cx_t, static_cast<float>( top_h + 3 ), cx_t, static_cast<float>( ih - 17 ),
                         Gdiplus::Color( 185, 148, 163, 184 ), 0.9f, true, 5.0f, 3.0f );

                // 俯视翼面 + 舵面通用绘制器（含投影阴影、渐变蒙皮、结构梁与铰链舵面）
                auto draw_top_surface = [&]( double xle0, double sp, double rc, double tc, double sw_d,
                                             Gdiplus::Color c_in, Gdiplus::Color c_mid, Gdiplus::Color c_out,
                                             Gdiplus::Color edge_c, Gdiplus::Color ctrl_fill, Gdiplus::Color ctrl_edge,
                                             double ctrl_eta0, double ctrl_eta1, double ctrl_cf,
                                             bool has_inboard_flap )
                {
                    const double hsp = 0.5 * sp;
                    const double xle_tip = wing_le_at( xle0, sp, rc, tc, sw_d, 1.0 );
                    // 柔和投影底影
                    for ( double sgn : { -1.0, 1.0 } )
                    {
                        std::vector<Gdiplus::PointF> sh = {
                            { tx( 0.0 ) + 2.0f, ty( xle0 ) + 2.5f },
                            { tx( sgn * hsp ) + 2.0f, ty( xle_tip ) + 2.5f },
                            { tx( sgn * hsp ) + 2.0f, ty( xle_tip + tc ) + 2.5f },
                            { tx( 0.0 ) + 2.0f, ty( xle0 + rc ) + 2.5f }
                        };
                        cv.Poly( sh, Gdiplus::Color( 24, 15, 23, 42 ), Gdiplus::Color( 0, 0, 0, 0 ), 0.0f );
                    }

                    for ( double sgn : { -1.0, 1.0 } )
                    {
                        std::vector<Gdiplus::PointF> poly;
                        if ( is_fw && sp == b )
                        {
                            // 飞翼中央翼身融合前缘边条圆滑过渡（带独立机身时贴合机头/机尾边界不穿出）
                            const double xle_kink = wing_le_at( xle0, sp, rc, tc, sw_d, 0.22 );
                            const double le_ext = has_body ? std::min( 0.06 * rc, 0.70 * std::max( 0.0, xle0 ) ) : 0.10 * rc;
                            const double te_ext = has_body ? std::min( 0.03 * rc, 0.50 * std::max( 0.0, L - xle0 - rc ) ) : 0.04 * rc;
                            poly = {
                                { tx( 0.0 ), ty( xle0 - le_ext ) },
                                { tx( sgn * 0.11 * hsp ), ty( xle0 + 0.02 * rc ) },
                                { tx( sgn * 0.22 * hsp ), ty( xle_kink ) },
                                { tx( sgn * hsp ), ty( xle_tip ) },
                                { tx( sgn * hsp ), ty( xle_tip + tc ) },
                                { tx( sgn * 0.22 * hsp ), ty( xle_kink + ( rc + ( tc - rc ) * 0.22 ) ) },
                                { tx( 0.0 ), ty( xle0 + rc + te_ext ) }
                            };
                        }
                        else
                        {
                            poly = {
                                { tx( 0.0 ), ty( xle0 ) },
                                { tx( sgn * hsp ), ty( xle_tip ) },
                                { tx( sgn * hsp ), ty( xle_tip + tc ) },
                                { tx( 0.0 ), ty( xle0 + rc ) }
                            };
                        }
                        const float xl = std::min( tx( 0.0 ), tx( sgn * hsp ) );
                        const float xr = std::max( tx( 0.0 ), tx( sgn * hsp ) );
                        cv.PolyHGrad( poly, xl, xr,
                                      sgn < 0 ? c_out : c_in, c_mid, sgn < 0 ? c_in : c_out,
                                      edge_c, 1.25f );

                        // 内段襟翼（仅主翼且常规/V尾/串列构型）
                        if ( has_inboard_flap )
                        {
                            const double e0 = std::min( 0.48, std::max( 0.14, R / std::max( hsp, 0.1 ) + 0.04 ) );
                            const double e1 = 0.54;
                            if ( e1 > e0 + 0.08 )
                            {
                                const double c0 = rc + ( tc - rc ) * e0;
                                const double c1 = rc + ( tc - rc ) * e1;
                                const double xl0 = wing_le_at( xle0, sp, rc, tc, sw_d, e0 );
                                const double xl1 = wing_le_at( xle0, sp, rc, tc, sw_d, e1 );
                                std::vector<Gdiplus::PointF> flp = {
                                    { tx( sgn * e0 * hsp ), ty( xl0 + 0.72 * c0 ) },
                                    { tx( sgn * e1 * hsp ), ty( xl1 + 0.72 * c1 ) },
                                    { tx( sgn * e1 * hsp ), ty( xl1 + c1 ) },
                                    { tx( sgn * e0 * hsp ), ty( xl0 + c0 ) }
                                };
                                cv.Poly( flp, Gdiplus::Color( 145, 147, 197, 253 ),
                                         Gdiplus::Color( 210, 37, 99, 235 ), 0.9f );
                            }
                        }

                        // 外段主操纵舵面（副翼 / 升降舵 / 升降副翼 / 鸭翼舵面）
                        if ( ctrl_eta1 > ctrl_eta0 + 0.05 )
                        {
                            const double c0 = rc + ( tc - rc ) * ctrl_eta0;
                            const double c1 = rc + ( tc - rc ) * ctrl_eta1;
                            const double xl0 = wing_le_at( xle0, sp, rc, tc, sw_d, ctrl_eta0 );
                            const double xl1 = wing_le_at( xle0, sp, rc, tc, sw_d, ctrl_eta1 );
                            std::vector<Gdiplus::PointF> cs = {
                                { tx( sgn * ctrl_eta0 * hsp ), ty( xl0 + ( 1.0 - ctrl_cf ) * c0 ) },
                                { tx( sgn * ctrl_eta1 * hsp ), ty( xl1 + ( 1.0 - ctrl_cf ) * c1 ) },
                                { tx( sgn * ctrl_eta1 * hsp ), ty( xl1 + c1 ) },
                                { tx( sgn * ctrl_eta0 * hsp ), ty( xl0 + c0 ) }
                            };
                            cv.Poly( cs, ctrl_fill, ctrl_edge, 1.0f );
                        }

                        // 0.25c 气动焦点弦线
                        cv.Line( tx( 0.0 ), ty( xle0 + 0.25 * rc ),
                                 tx( sgn * hsp ), ty( xle_tip + 0.25 * tc ),
                                 Gdiplus::Color( 170, 2, 132, 199 ), 0.85f, true, 3.5f, 2.5f );
                    }
                };

                // 1) 主翼
                draw_top_surface( x_wing_le, b, cr, ct, sweep_deg,
                                  Gdiplus::Color( 255, 219, 234, 254 ),
                                  Gdiplus::Color( 255, 178, 212, 254 ),
                                  Gdiplus::Color( 255, 147, 197, 253 ),
                                  Gdiplus::Color( 255, 29, 78, 216 ),
                                  Gdiplus::Color( 195, 125, 211, 252 ),
                                  Gdiplus::Color( 235, 3, 105, 161 ),
                                  is_fw ? 0.42 : 0.56, 0.94, 0.27,
                                  !is_fw && !is_canard );

                // 2) 翼梢小翼俯视投影（真实外倾梯形小翼）
                if ( has_winglet && wl_dy > 1e-4 )
                {
                    for ( double sgn : { -1.0, 1.0 } )
                    {
                        std::vector<Gdiplus::PointF> wl = {
                            { tx( sgn * hs ), ty( x_tip_le + 0.12 * ct ) },
                            { tx( sgn * ( hs + wl_dy ) ), ty( x_tip_le + 0.48 * ct ) },
                            { tx( sgn * ( hs + wl_dy ) ), ty( x_tip_le + 1.06 * ct ) },
                            { tx( sgn * hs ), ty( x_tip_le + ct ) }
                        };
                        cv.Poly( wl, Gdiplus::Color( 235, 94, 234, 212 ),
                                 Gdiplus::Color( 255, 15, 118, 110 ), 1.1f );
                    }
                }

                // 3) 平尾 / V尾 / 鸭翼 / 串列后翼
                if ( h_span > 0.0 )
                {
                    if ( is_vtail )
                    {
                        draw_top_surface( x_ht, h_span, h_root, h_tip, h_sweep,
                                          Gdiplus::Color( 255, 237, 233, 254 ),
                                          Gdiplus::Color( 255, 211, 198, 254 ),
                                          Gdiplus::Color( 255, 196, 181, 253 ),
                                          Gdiplus::Color( 255, 109, 40, 217 ),
                                          Gdiplus::Color( 205, 167, 139, 250 ),
                                          Gdiplus::Color( 240, 91, 33, 182 ),
                                          0.16, 0.94, 0.32, false );
                    }
                    else if ( is_tandem )
                    {
                        draw_top_surface( x_ht, h_span, h_root, h_tip, h_sweep,
                                          Gdiplus::Color( 255, 204, 251, 241 ),
                                          Gdiplus::Color( 255, 153, 246, 228 ),
                                          Gdiplus::Color( 255, 110, 231, 183 ),
                                          Gdiplus::Color( 255, 15, 118, 110 ),
                                          Gdiplus::Color( 195, 94, 234, 212 ),
                                          Gdiplus::Color( 235, 13, 148, 136 ),
                                          0.48, 0.94, 0.28, true );
                    }
                    else
                    {
                        draw_top_surface( x_ht, h_span, h_root, h_tip, h_sweep,
                                          Gdiplus::Color( 255, 220, 252, 231 ),
                                          Gdiplus::Color( 255, 187, 247, 208 ),
                                          Gdiplus::Color( 255, 134, 239, 172 ),
                                          Gdiplus::Color( 255, 21, 128, 61 ),
                                          Gdiplus::Color( 200, 110, 231, 183 ),
                                          Gdiplus::Color( 235, 22, 101, 52 ),
                                          0.16, 0.94, 0.32, false );
                    }
                }

                // 4) 流线型机身（36 站位尖拱鼻锥 + 圆柱光影渐变 + 玻璃座舱罩 + 翼根整流包角）
                if ( has_body || has_bwb_pod )
                {
                    // 翼根流线包角整流罩
                    if ( !is_fw && has_body )
                    {
                        for ( double sgn : { -1.0, 1.0 } )
                        {
                            std::vector<Gdiplus::PointF> fair = {
                                { tx( sgn * 0.85 * R ), ty( x_wing_le - 0.16 * cr ) },
                                { tx( sgn * 1.38 * R ), ty( x_wing_le + 0.12 * cr ) },
                                { tx( sgn * 1.32 * R ), ty( x_wing_le + 0.92 * cr ) },
                                { tx( sgn * 0.85 * R ), ty( x_wing_le + 1.15 * cr ) }
                            };
                            cv.Poly( fair, Gdiplus::Color( 165, 253, 224, 71 ),
                                     Gdiplus::Color( 120, 180, 83, 9 ), 0.7f );
                        }
                    }

                    const double pod_x0 = has_bwb_pod ? ( x_wing_le - 0.10 * cr ) : 0.0;
                    const double pod_L  = has_bwb_pod ? ( 1.14 * cr ) : L;
                    const double pod_R  = has_bwb_pod ? std::min( 0.055 * b, 0.22 * cr ) : R;

                    std::vector<Gdiplus::PointF> body_pts;
                    const int NS = 26;
                    body_pts.reserve( static_cast<size_t>( NS * 2 + 2 ) );
                    for ( int i = 0; i <= NS; ++i )
                    {
                        const double u = static_cast<double>( i ) / NS;
                        double hw = 0, zt = 0, zb = 0;
                        EvalFuselageStation( u, pod_R, is_jet, hw, zt, zb );
                        body_pts.push_back( { tx( hw ), ty( pod_x0 + u * pod_L ) } );
                    }
                    for ( int i = NS; i >= 0; --i )
                    {
                        const double u = static_cast<double>( i ) / NS;
                        double hw = 0, zt = 0, zb = 0;
                        EvalFuselageStation( u, pod_R, is_jet, hw, zt, zb );
                        body_pts.push_back( { tx( -hw ), ty( pod_x0 + u * pod_L ) } );
                    }
                    if ( has_bwb_pod )
                    {
                        cv.PolyHGrad( body_pts, tx( -pod_R ), tx( pod_R ),
                                      Gdiplus::Color( 220, 147, 197, 253 ),
                                      Gdiplus::Color( 235, 224, 242, 254 ),
                                      Gdiplus::Color( 220, 125, 181, 248 ),
                                      Gdiplus::Color( 210, 37, 99, 235 ), 1.0f );
                    }
                    else
                    {
                        cv.PolyHGrad( body_pts, tx( -pod_R ), tx( pod_R ),
                                      Gdiplus::Color( 255, 245, 182, 66 ),
                                      Gdiplus::Color( 255, 254, 243, 199 ),
                                      Gdiplus::Color( 255, 234, 152, 28 ),
                                      Gdiplus::Color( 255, 161, 98, 7 ), 1.25f );
                    }

                    // 机头雷达罩分界线 + 座舱/光电舱玻璃罩（含高光条）
                    if ( has_body )
                    {
                        cv.Ellipse( cx_t, ty( 0.25 * L ),
                                    std::max( 2.4f, static_cast<float>( 0.56 * R ) * sc ),
                                    std::max( 4.5f, static_cast<float>( 0.105 * L ) * sc ),
                                    Gdiplus::Color( 235, 30, 58, 95 ),
                                    Gdiplus::Color( 255, 15, 23, 42 ), 1.0f );
                        cv.Ellipse( cx_t - std::max( 0.8f, static_cast<float>( 0.16 * R ) * sc ),
                                    ty( 0.23 * L ),
                                    std::max( 1.0f, static_cast<float>( 0.18 * R ) * sc ),
                                    std::max( 2.2f, static_cast<float>( 0.055 * L ) * sc ),
                                    Gdiplus::Color( 140, 186, 230, 253 ) );
                    }
                }

                // 5) 垂直尾翼 / 双垂尾俯视厚度脊与方向舵分缝
                if ( v_height > 0.0 && !is_vtail )
                {
                    auto draw_fin_top = [&]( double y_pos )
                    {
                        const float wf = std::max( 1.6f, static_cast<float>( 0.045 * v_root ) * sc );
                        const float y0f = ty( x_vt );
                        const float y1f = ty( x_vt + v_root * 0.70 );
                        const float y2f = ty( x_vt + v_root * 1.06 );
                        std::vector<Gdiplus::PointF> fin = {
                            { tx( y_pos ), y0f },
                            { tx( y_pos ) + wf, y0f + 0.28f * ( y2f - y0f ) },
                            { tx( y_pos ) + 0.7f * wf, y2f },
                            { tx( y_pos ) - 0.7f * wf, y2f },
                            { tx( y_pos ) - wf, y0f + 0.28f * ( y2f - y0f ) }
                        };
                        cv.Poly( fin, Gdiplus::Color( 245, 251, 146, 60 ),
                                 Gdiplus::Color( 255, 154, 52, 18 ), 1.0f );
                        cv.Line( tx( y_pos ) - 0.8f * wf, y1f, tx( y_pos ) + 0.8f * wf, y1f,
                                 Gdiplus::Color( 240, 124, 45, 18 ), 0.9f );
                    };
                    if ( config == "conventional" && twin_vtail && h_span > 0.0 )
                    {
                        draw_fin_top( -0.5 * h_span );
                        draw_fin_top(  0.5 * h_span );
                    }
                    else
                    {
                        draw_fin_top( 0.0 );
                    }
                }

                // 6) 涡喷尾喷管（螺旋桨不在此气动机体预览中绘制）
                if ( is_jet )
                {
                    const float r_noz = std::max( 2.0f, static_cast<float>( 0.36 * R ) * sc );
                    cv.FillRect( cx_t - r_noz, ty( L - 0.03 * L ), 2.0f * r_noz, std::max( 2.5f, static_cast<float>( 0.04 * L ) * sc ),
                                 Gdiplus::Color( 240, 71, 85, 105 ) );
                    std::vector<Gdiplus::PointF> plume = {
                        { cx_t - 0.8f * r_noz, ty( L + 0.01 * L ) },
                        { cx_t + 0.8f * r_noz, ty( L + 0.01 * L ) },
                        { cx_t, ty( L + 0.10 * L ) }
                    };
                    cv.Poly( plume, Gdiplus::Color( 130, 251, 146, 60 ), Gdiplus::Color( 0, 0, 0, 0 ), 0.0f );
                }

                // 7) MAC 平均气动弦标尺（右侧 y = +y_mac 处）
                {
                    const float xm = tx( y_mac );
                    const float ym0 = ty( x_mac_le );
                    const float ym1 = ty( x_mac_le + c_mac );
                    cv.Line( xm, ym0, xm, ym1, Gdiplus::Color( 215, 71, 85, 105 ), 1.3f );
                    cv.Line( xm - 3.0f, ym0, xm + 3.0f, ym0, Gdiplus::Color( 215, 71, 85, 105 ), 1.1f );
                    cv.Line( xm - 3.0f, ym1, xm + 3.0f, ym1, Gdiplus::Color( 215, 71, 85, 105 ), 1.1f );
                }

                // 8) 航空标准 CG（红白四分靶标）与 NP（翠绿菱形焦点）
                {
                    const float y_cg_f = ty( x_cg );
                    const float y_np_f = ty( x_np );
                    // NP 菱形
                    std::vector<Gdiplus::PointF> np_d = {
                        { cx_t, y_np_f - 4.2f }, { cx_t + 4.2f, y_np_f },
                        { cx_t, y_np_f + 4.2f }, { cx_t - 4.2f, y_np_f }
                    };
                    cv.Poly( np_d, Gdiplus::Color( 255, 16, 185, 129 ),
                             Gdiplus::Color( 255, 6, 95, 70 ), 1.1f );
                    // CG 十字靶标
                    cv.Circle( cx_t, y_cg_f, 4.3f, Gdiplus::Color( 255, 255, 255 ),
                               Gdiplus::Color( 255, 220, 38, 38 ), 1.3f );
                    cv.Circle( cx_t, y_cg_f, 2.2f, Gdiplus::Color( 255, 220, 38, 38 ) );
                    cv.Line( cx_t - 5.6f, y_cg_f, cx_t + 5.6f, y_cg_f, Gdiplus::Color( 230, 185, 28, 28 ), 0.9f );
                }

                // 9) 底部翼展工程尺寸标注线
                {
                    const float yd = static_cast<float>( ih - 9 );
                    const float xl = tx( -hs ), xr = tx( hs );
                    cv.Line( xl, yd - 4.0f, xl, yd + 3.0f, Gdiplus::Color( 200, 100, 116, 139 ), 1.0f );
                    cv.Line( xr, yd - 4.0f, xr, yd + 3.0f, Gdiplus::Color( 200, 100, 116, 139 ), 1.0f );
                    cv.Line( xl + 2.0f, yd, xr - 2.0f, yd, Gdiplus::Color( 185, 100, 116, 139 ), 0.9f );
                }
            }

            // =================================================================
            // 视图 B & C（右侧 40% 分栏）：上=侧视投影 (SIDE)，下=迎面正视 (FRONT)
            // 直观反映垂尾容积 Vv、V尾上反角、主翼上反角、翼梢小翼高度、鸭翼/串列翼高低差
            // =================================================================
            if ( three_view_mode )
            {
                const float rx0 = static_cast<float>( split_x );
                const float rw_pane = static_cast<float>( iw - split_x );
                const float mid_y = static_cast<float>( top_h ) + 0.50f * static_cast<float>( ih - top_h );
                cv.Line( rx0, static_cast<float>( top_h ), rx0, static_cast<float>( ih ),
                         Gdiplus::Color( 255, 186, 201, 220 ), 1.0f );
                cv.Line( rx0, mid_y, static_cast<float>( iw ), mid_y,
                         Gdiplus::Color( 255, 186, 201, 220 ), 1.0f );

                // ---- B. 右上：侧视图 (机头朝左，+X 向右，+Z 向上) ----
                {
                    const bool inv_vt = ( is_vtail && vtail_sgn < 0.0 );
                    const double z_v_base = inv_vt ? -0.35 * R : 0.45 * R;
                    const double z_v_tip = is_vtail ? ( z_v_base + vtail_sgn * v_height ) : ( z_v_base + v_height );
                    const double z_top_max = std::max( { 1.35 * R, inv_vt ? 0.0 : ( z_v_tip + 0.15 * R ), hs * std::sin( dih_rad ) + wl_dz + 0.3 * R } );
                    const double z_bot_min = std::min( -1.15 * R, inv_vt ? ( z_v_tip - 0.15 * R ) : -1.15 * R );
                    const double side_h_m = std::max( 0.25, z_top_max - z_bot_min );
                    const float pad_x = 10.0f, pad_y = 11.0f;
                    const float sc_s = std::max( 1.0f, std::min( ( rw_pane - 2.0f * pad_x ) / static_cast<float>( total_len_m ),
                                                                 ( ( mid_y - top_h ) - 2.0f * pad_y ) / static_cast<float>( side_h_m ) ) );
                    const float x_org = rx0 + 0.5f * ( rw_pane - static_cast<float>( total_len_m ) * sc_s )
                                      - static_cast<float>( x_min_m ) * sc_s;
                    const float z_org = static_cast<float>( top_h ) + pad_y + 2.0f + static_cast<float>( z_top_max ) * sc_s;
                    auto sx = [&]( double xm ) -> float { return x_org + static_cast<float>( xm ) * sc_s; };
                    auto sz = [&]( double zm ) -> float { return z_org - static_cast<float>( zm ) * sc_s; };

                    cv.Line( rx0 + 5.0f, sz( 0.0 ), static_cast<float>( iw - 5 ), sz( 0.0 ),
                             Gdiplus::Color( 140, 148, 163, 184 ), 0.7f, true );

                    // 垂尾 / V尾（含倒 V 尾）侧视投影
                    if ( v_height > 0.0 )
                    {
                        const double xv0 = is_vtail ? x_ht : x_vt;
                        const double vr0 = is_vtail ? h_root : v_root;
                        const double vt0 = is_vtail ? h_tip : v_tip;
                        const double x_top_le = xv0 + 0.42 * vr0 + 0.22 * v_height;
                        std::vector<Gdiplus::PointF> vf = {
                            { sx( xv0 - 0.15 * vr0 ), sz( z_v_base ) },
                            { sx( xv0 ), sz( inv_vt ? ( z_v_base - 0.20 * R ) : ( z_v_base + 0.20 * R ) ) },
                            { sx( x_top_le ), sz( z_v_tip ) },
                            { sx( x_top_le + vt0 ), sz( z_v_tip ) },
                            { sx( xv0 + vr0 ), sz( z_v_base ) }
                        };
                        cv.Poly( vf,
                                 is_vtail ? Gdiplus::Color( 230, 196, 181, 253 ) : Gdiplus::Color( 235, 253, 186, 116 ),
                                 is_vtail ? Gdiplus::Color( 255, 109, 40, 217 ) : Gdiplus::Color( 255, 194, 65, 12 ),
                                 1.1f );
                        // 方向舵铰链线
                        cv.Line( sx( x_top_le + 0.66 * vt0 ), sz( z_v_tip ),
                                 sx( xv0 + 0.68 * vr0 ), sz( inv_vt ? ( z_v_base - 0.03 * R ) : ( z_v_base + 0.03 * R ) ),
                                 is_vtail ? Gdiplus::Color( 210, 91, 33, 182 ) : Gdiplus::Color( 215, 154, 52, 18 ), 0.85f );
                    }

                    // 机身侧视轮廓 + 座舱盖
                    if ( has_body )
                    {
                        std::vector<Gdiplus::PointF> side_body;
                        const int NS = 26;
                        for ( int i = 0; i <= NS; ++i )
                        {
                            const double u = static_cast<double>( i ) / NS;
                            double hw, zt, zb;
                            EvalFuselageStation( u, R, is_jet, hw, zt, zb );
                            side_body.push_back( { sx( u * L ), sz( zt ) } );
                        }
                        for ( int i = NS; i >= 0; --i )
                        {
                            const double u = static_cast<double>( i ) / NS;
                            double hw, zt, zb;
                            EvalFuselageStation( u, R, is_jet, hw, zt, zb );
                            side_body.push_back( { sx( u * L ), sz( zb ) } );
                        }
                        cv.PolyVGrad( side_body, sz( 1.35 * R ), sz( -R ),
                                      Gdiplus::Color( 255, 254, 243, 199 ),
                                      Gdiplus::Color( 255, 251, 191, 36 ),
                                      Gdiplus::Color( 255, 217, 119, 6 ),
                                      Gdiplus::Color( 255, 146, 64, 14 ), 1.1f );

                        // 侧视座舱罩
                        if ( !is_fw || fuselage_enabled )
                        {
                            std::vector<Gdiplus::PointF> can_pts;
                            for ( int i = 0; i <= 10; ++i )
                            {
                                const double u = 0.14 + 0.24 * ( static_cast<double>( i ) / 10.0 );
                                double hw, zt, zb;
                                EvalFuselageStation( u, R, is_jet, hw, zt, zb );
                                can_pts.push_back( { sx( u * L ), sz( zt ) } );
                            }
                            can_pts.push_back( { sx( 0.38 * L ), sz( 0.72 * R ) } );
                            can_pts.push_back( { sx( 0.14 * L ), sz( 0.56 * R ) } );
                            cv.Poly( can_pts, Gdiplus::Color( 230, 30, 58, 95 ),
                                     Gdiplus::Color( 255, 15, 23, 42 ), 0.9f );
                        }
                    }

                    // 侧视翼根 NACA 翼型截面（以及小翼上扬投影、鸭翼/串列后翼高低错位）
                    auto draw_side_airfoil = [&]( double xle_s, double ch_s, double z_off, Gdiplus::Color fc, Gdiplus::Color ec )
                    {
                        std::vector<Gdiplus::PointF> af;
                        const double tc_r = 0.13;
                        for ( int i = 0; i <= 12; ++i )
                        {
                            const double u = static_cast<double>( i ) / 12.0;
                            const double yt = 5.0 * tc_r * ( 0.2969 * std::sqrt( u ) - 0.1260 * u - 0.3516 * u * u + 0.2843 * u * u * u - 0.1015 * u * u * u * u );
                            const double yc = 0.025 * 4.0 * u * ( 1.0 - u );
                            af.push_back( { sx( xle_s + u * ch_s ), sz( z_off + ( yc + yt ) * ch_s ) } );
                        }
                        for ( int i = 12; i >= 1; --i )
                        {
                            const double u = static_cast<double>( i ) / 12.0;
                            const double yt = 5.0 * tc_r * ( 0.2969 * std::sqrt( u ) - 0.1260 * u - 0.3516 * u * u + 0.2843 * u * u * u - 0.1015 * u * u * u * u );
                            const double yc = 0.025 * 4.0 * u * ( 1.0 - u );
                            af.push_back( { sx( xle_s + u * ch_s ), sz( z_off + ( yc - yt ) * ch_s ) } );
                        }
                        cv.Poly( af, fc, ec, 1.0f );
                    };

                    if ( has_winglet && wl_dz > 1e-4 )
                    {
                        const double z_tip = hs * std::sin( dih_rad );
                        std::vector<Gdiplus::PointF> wls = {
                            { sx( x_tip_le ), sz( z_tip ) },
                            { sx( x_tip_le + 0.42 * ct ), sz( z_tip + wl_dz ) },
                            { sx( x_tip_le + 1.05 * ct ), sz( z_tip + wl_dz ) },
                            { sx( x_tip_le + ct ), sz( z_tip ) }
                        };
                        cv.Poly( wls, Gdiplus::Color( 190, 94, 234, 212 ),
                                 Gdiplus::Color( 235, 15, 118, 110 ), 0.9f );
                    }
                    draw_side_airfoil( x_wing_le, cr, is_tandem ? -0.18 * R : 0.08 * R,
                                       Gdiplus::Color( 240, 147, 197, 253 ), Gdiplus::Color( 255, 29, 78, 216 ) );
                    if ( h_span > 0.0 && !is_vtail )
                    {
                        const double z_h = is_tandem ? ( 0.52 * R ) : ( is_canard ? 0.22 * R : 0.28 * R );
                        draw_side_airfoil( x_ht, h_root, z_h,
                                           Gdiplus::Color( 240, 134, 239, 172 ), Gdiplus::Color( 255, 21, 128, 61 ) );
                    }
                }

                // ---- C. 右下：迎面正视图 (展示主翼上反角、V尾夹角、双垂尾、小翼、串列翼上下错位) ----
                {
                    const double z_tip = hs * std::sin( dih_rad );
                    const bool inv_vt_f = ( is_vtail && vtail_sgn < 0.0 );
                    const double z_r_vt = inv_vt_f ? -0.20 * R : 0.24 * R;
                    const double z_t_vt = z_r_vt + ( is_vtail ? vtail_sgn * v_height : 0.0 );
                    const double z_top_f = std::max( { 1.35 * R, inv_vt_f ? 0.0 : ( v_height + 0.40 * R ), z_tip + wl_dz + 0.15 * R, 0.10 * b } );
                    const double z_bot_f = std::min( { -1.15 * R, z_tip - 0.25 * R, inv_vt_f ? ( z_t_vt - 0.15 * R ) : -1.15 * R } );
                    const double fh_m = std::max( 0.25, z_top_f - z_bot_f );
                    const float pad_x = 10.0f, pad_y = 10.0f;
                    const float sc_f = std::max( 1.0f, std::min( ( rw_pane - 2.0f * pad_x ) / static_cast<float>( total_span_m ),
                                                                 ( ( ih - mid_y ) - 2.0f * pad_y ) / static_cast<float>( fh_m ) ) );
                    const float cx_f = rx0 + 0.5f * rw_pane;
                    const float z0_f = mid_y + pad_y + 2.0f + static_cast<float>( z_top_f ) * sc_f;
                    auto fx = [&]( double ym ) -> float { return cx_f + static_cast<float>( ym ) * sc_f; };
                    auto fz = [&]( double zm ) -> float { return z0_f - static_cast<float>( zm ) * sc_f; };

                    cv.Line( rx0 + 5.0f, fz( 0.0 ), static_cast<float>( iw - 5 ), fz( 0.0 ),
                             Gdiplus::Color( 140, 148, 163, 184 ), 0.7f, true );

                    // 平尾 / V尾（含倒 V 尾） / 鸭翼 / 串列后翼正视
                    if ( h_span > 0.0 )
                    {
                        const double hhs = 0.5 * h_span;
                        const double z_r = is_tandem ? 0.52 * R : ( inv_vt_f ? -0.20 * R : 0.24 * R );
                        const double z_t = is_vtail ? ( z_r + vtail_sgn * v_height ) : ( is_tandem ? z_r + hhs * std::sin( dih_rad ) : z_r );
                        const double th_r = std::max( 0.04 * R, 0.055 * h_root );
                        for ( double sgn : { -1.0, 1.0 } )
                        {
                            std::vector<Gdiplus::PointF> hp = {
                                { fx( 0.0 ), fz( z_r + th_r ) },
                                { fx( sgn * hhs ), fz( z_t + 0.55 * th_r ) },
                                { fx( sgn * hhs ), fz( z_t - 0.55 * th_r ) },
                                { fx( 0.0 ), fz( z_r - th_r ) }
                            };
                            cv.Poly( hp,
                                     is_vtail ? Gdiplus::Color( 235, 196, 181, 253 ) : Gdiplus::Color( 235, 134, 239, 172 ),
                                     is_vtail ? Gdiplus::Color( 255, 109, 40, 217 ) : Gdiplus::Color( 255, 21, 128, 61 ),
                                     1.05f );
                        }
                    }

                    // 垂尾 / 双垂尾正视
                    if ( v_height > 0.0 && !is_vtail )
                    {
                        auto draw_fin_front = [&]( double y_c )
                        {
                            const double tw = std::max( 0.06 * R, 0.04 * v_root );
                            std::vector<Gdiplus::PointF> fp = {
                                { fx( y_c - tw ), fz( 0.24 * R ) },
                                { fx( y_c - 0.45 * tw ), fz( 0.35 * R + v_height ) },
                                { fx( y_c + 0.45 * tw ), fz( 0.35 * R + v_height ) },
                                { fx( y_c + tw ), fz( 0.24 * R ) }
                            };
                            cv.Poly( fp, Gdiplus::Color( 240, 251, 146, 60 ),
                                     Gdiplus::Color( 255, 194, 65, 12 ), 1.0f );
                        };
                        if ( config == "conventional" && twin_vtail && h_span > 0.0 )
                        {
                            draw_fin_front( -0.5 * h_span );
                            draw_fin_front(  0.5 * h_span );
                        }
                        else
                        {
                            draw_fin_front( 0.0 );
                        }
                    }

                    // 主翼正视（含真实厚度锥削与上反角 + 翼梢小翼）
                    {
                        const double z_root = is_tandem ? -0.18 * R : 0.05 * R;
                        const double th_root = std::max( 0.14 * R, 0.065 * cr );
                        const double th_tip = std::max( 0.05 * R, 0.055 * ct );
                        for ( double sgn : { -1.0, 1.0 } )
                        {
                            std::vector<Gdiplus::PointF> wp = {
                                { fx( 0.0 ), fz( z_root + th_root ) },
                                { fx( sgn * hs ), fz( z_root + z_tip + th_tip ) },
                                { fx( sgn * hs ), fz( z_root + z_tip - 0.65 * th_tip ) },
                                { fx( 0.0 ), fz( z_root - 0.70 * th_root ) }
                            };
                            cv.Poly( wp, Gdiplus::Color( 245, 147, 197, 253 ),
                                     Gdiplus::Color( 255, 29, 78, 216 ), 1.15f );

                            if ( has_winglet && wl_h > 1e-4 )
                            {
                                std::vector<Gdiplus::PointF> wlf = {
                                    { fx( sgn * hs ), fz( z_root + z_tip + 0.6 * th_tip ) },
                                    { fx( sgn * ( hs + wl_dy ) ), fz( z_root + z_tip + wl_dz ) },
                                    { fx( sgn * ( hs + wl_dy * 0.85 ) ), fz( z_root + z_tip + wl_dz ) },
                                    { fx( sgn * ( hs - 0.5 * th_tip ) ), fz( z_root + z_tip - 0.4 * th_tip ) }
                                };
                                cv.Poly( wlf, Gdiplus::Color( 240, 94, 234, 212 ),
                                         Gdiplus::Color( 255, 15, 118, 110 ), 1.0f );
                            }
                        }
                    }

                    // 机身正视圆截面 + 座舱拱顶
                    if ( has_body )
                    {
                        const float rf = std::max( 2.8f, static_cast<float>( R ) * sc_f );
                        if ( !is_fw || fuselage_enabled )
                        {
                            cv.Ellipse( cx_f, fz( 0.62 * R ), 0.58f * rf, 0.56f * rf,
                                        Gdiplus::Color( 235, 30, 58, 95 ),
                                        Gdiplus::Color( 255, 15, 23, 42 ), 0.9f );
                        }
                        cv.Circle( cx_f, fz( 0.0 ), rf,
                                   Gdiplus::Color( 255, 253, 224, 71 ),
                                   Gdiplus::Color( 255, 161, 98, 7 ), 1.2f );
                    }
                }
            }

            cv.BlitHiDpiToFltk( ix, iy );
        }

        // Crisp ClearType UTF-8 标题、视图标签与尺寸读数
        fl_font( FL_HELVETICA_BOLD, 10 );
        fl_color( fl_rgb_color( 15, 23, 42 ) );
        const std::string hdr = "b=" + Fmt( b, 2 ) + "m  MAC=" + Fmt( c_mac, 2 ) + "m  L=" + Fmt( L, 2 ) + "m";
        const int hdr_w = static_cast<int>( fl_width( hdr.c_str() ) );
        fl_draw( hdr.c_str(), ix + 6, iy + 13 );

        fl_font( FL_HELVETICA_BOLD, 10 );
        fl_color( fl_rgb_color( 185, 28, 28 ) );
        const int cg_x = ix + 16 + hdr_w;
        fl_draw( "⊕CG", cg_x, iy + 13 );
        fl_color( fl_rgb_color( 5, 150, 105 ) );
        fl_draw( "◆NP", cg_x + 38, iy + 13 );

        const char* mode_tag = three_view_mode ? "[三视图⇄]" : "[俯视图⇄]";
        fl_font( FL_HELVETICA_BOLD, 10 );
        fl_color( fl_rgb_color( 29, 78, 216 ) );
        const int tw = static_cast<int>( fl_width( mode_tag ) );
        fl_draw( mode_tag, ix + iw - tw - 6, iy + 13 );

        const int split_x = three_view_mode ? static_cast<int>( std::round( iw * 0.60 ) ) : iw;
        fl_font( FL_HELVETICA, 9 );
        fl_color( fl_rgb_color( 100, 116, 139 ) );
        fl_draw( "俯视 TOP", ix + 6, iy + 30 );
        const std::string b_lbl = "b = " + Fmt( b, 2 ) + " m";
        fl_draw( b_lbl.c_str(), ix + split_x / 2 - static_cast<int>( fl_width( b_lbl.c_str() ) ) / 2, iy + ih - 2 );
        if ( three_view_mode )
        {
            const int mid_y = 18 + ( ih - 18 ) / 2;
            fl_draw( "侧视 SIDE", ix + split_x + 5, iy + 30 );
            fl_draw( "正视 FRONT", ix + split_x + 5, iy + mid_y + 12 );
        }

        fl_pop_clip();
    }
};

// ===========================================================================
// 自定义原生 FLTK 3D/2D 实时预览画布：2. 螺旋桨 3D 交互旋转预览 + 2D 盘面预览
// ===========================================================================
class PropellerPreviewWidget : public Fl_Widget
{
public:
    PropellerPreviewWidget( int X, int Y, int W, int H ) : Fl_Widget( X, Y, W, H ) {}

    bool view_3d = true;    // true=3D交互视图（默认），false=2D盘面俯视图
    bool show_wake = true;  // 3D 模式下显示 BEMT 螺旋尾迹
    int prop_type_idx = 0;  // 0=electric, 1=fuel, 2=helicopter
    bool coaxial = false;
    int blades = 4;
    double diameter_m = 0.508;
    double pitch_m = 0.3048;
    double coax_spacing_m = 0.15;
    double chord_root = 1.0, chord_mid = 1.0, chord_tip = 1.0;
    double twist_root = 0.0, twist_tip = 0.0;
    double thick_root = 1.0, thick_tip = 1.0;
    double precone_deg = 0.0;
    double rake_root = 0.0, rake_tip = 0.0;
    double sweep_root = 0.0, sweep_tip = 0.0;
    double skew_root = 0.0, skew_tip = 0.0;
    double rpm = 3500.0;
    double vinf_ms = 0.0;
    double spin_angle = 0.0;

    // 交互 3D 轨道相机（左键拖动旋转、滚轮缩放、双击/右键复位）
    double cam_yaw = 0.72;
    double cam_pitch = 0.38;
    double cam_zoom = 1.00;
    bool dragging = false;
    int last_mx = 0;
    int last_my = 0;
    std::unique_ptr<AaCanvas2x> m_Canvas;

    void ResetCamera()
    {
        cam_yaw = 0.72;
        cam_pitch = 0.38;
        cam_zoom = 1.00;
        redraw();
    }

    int handle( int event ) override
    {
        if ( !view_3d ) return Fl_Widget::handle( event );
        switch ( event )
        {
        case FL_ENTER:
        case FL_LEAVE:
            return 1;
        case FL_PUSH:
            if ( Fl::event_button() == FL_LEFT_MOUSE )
            {
                if ( Fl::event_clicks() > 0 )
                {
                    ResetCamera();
                    dragging = false;
                    return 1;
                }
                dragging = true;
                last_mx = Fl::event_x();
                last_my = Fl::event_y();
                return 1;
            }
            if ( Fl::event_button() == FL_RIGHT_MOUSE )
            {
                ResetCamera();
                return 1;
            }
            break;
        case FL_DRAG:
            if ( dragging )
            {
                const int mx = Fl::event_x();
                const int my = Fl::event_y();
                cam_yaw += ( mx - last_mx ) * 0.013;
                cam_pitch = std::max( -1.42, std::min( 1.42, cam_pitch + ( my - last_my ) * 0.013 ) );
                last_mx = mx;
                last_my = my;
                redraw();
                return 1;
            }
            break;
        case FL_RELEASE:
            if ( dragging ) { dragging = false; redraw(); return 1; }
            break;
        case FL_MOUSEWHEEL:
            if ( Fl::event_inside( this ) )
            {
                const int dy = Fl::event_dy();
                if ( dy != 0 )
                {
                    cam_zoom = std::max( 0.45, std::min( 2.40, cam_zoom * ( dy < 0 ? 1.10 : 0.91 ) ) );
                    redraw();
                    return 1;
                }
            }
            break;
        default:
            break;
        }
        return Fl_Widget::handle( event );
    }

    void draw() override
    {
        if ( view_3d ) Draw3D();
        else Draw2D();
    }

private:
    struct P3 { double x, y, z; };
    static double ClampD( double v, double lo, double hi )
    {
        return v < lo ? lo : ( v > hi ? hi : v );
    }

    void Draw3D()
    {
        fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), fl_rgb_color( 11, 17, 32 ) );
        const int ix = x() + 2, iy = y() + 2, iw = w() - 4, ih = h() - 4;
        if ( iw < 40 || ih < 40 ) return;
        fl_push_clip( ix, iy, iw, ih );

        const double cy = std::cos( cam_yaw ), sy = std::sin( cam_yaw );
        const double cp = std::cos( cam_pitch ), sp = std::sin( cam_pitch );
        const double scale = std::min( iw, ih ) * 0.45 * cam_zoom;
        const float cx = iw * 0.45f;
        const float cz = ih * 0.53f;

        auto p_sub = []( P3 a, P3 b ) -> P3 { return { a.x - b.x, a.y - b.y, a.z - b.z }; };
        auto p_add = []( P3 a, P3 b ) -> P3 { return { a.x + b.x, a.y + b.y, a.z + b.z }; };
        auto p_mul = []( P3 a, double s ) -> P3 { return { a.x * s, a.y * s, a.z * s }; };
        auto p_dot = []( P3 a, P3 b ) -> double { return a.x * b.x + a.y * b.y + a.z * b.z; };
        auto p_cross = []( P3 a, P3 b ) -> P3
        {
            return { a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x };
        };
        auto p_norm = []( P3 a ) -> P3
        {
            const double l = std::sqrt( a.x * a.x + a.y * a.y + a.z * a.z );
            return ( l > 1e-9 ) ? P3{ a.x / l, a.y / l, a.z / l } : P3{ 1.0, 0.0, 0.0 };
        };

        // py_d 为沿视线远离相机深度（越大越远），近大远小正透视投影
        auto proj = [&]( P3 p, double& depth_out ) -> Gdiplus::PointF
        {
            const double rx = p.x * cy - p.y * sy;
            const double ry = p.x * sy + p.y * cy;
            const double rz = p.z;
            const double py_d = ry * cp - rz * sp;
            const double pz_u = ry * sp + rz * cp;
            const double persp = 3.6 / std::max( 1.2, 3.6 + py_d * 0.40 );
            depth_out = py_d;
            return Gdiplus::PointF(
                cx + static_cast<float>( rx * scale * persp ),
                cz - static_cast<float>( pz_u * scale * persp ) );
        };

        const double* base_c = ( prop_type_idx == 1 ) ? kChordFuel :
                               ( prop_type_idx == 2 ? kChordHeli : kChordElectric );
        auto interp_base_c = [&]( double rf ) -> double
        {
            if ( rf <= kPropRFrac[0] ) return base_c[0] * ( 0.68 + 0.32 * ( rf / kPropRFrac[0] ) );
            if ( rf >= kPropRFrac[9] ) return base_c[9];
            for ( int i = 0; i < 9; ++i )
            {
                if ( rf >= kPropRFrac[i] && rf <= kPropRFrac[i + 1] )
                {
                    const double u = ( rf - kPropRFrac[i] ) / ( kPropRFrac[i + 1] - kPropRFrac[i] );
                    return base_c[i] + u * ( base_c[i + 1] - base_c[i] );
                }
            }
            return base_c[5];
        };
        auto chord_mult = [&]( double rf )
        {
            if ( rf <= 0.20 ) return chord_root;
            if ( rf <= 0.60 ) return chord_root + ( chord_mid - chord_root ) * ( rf - 0.20 ) / 0.40;
            return chord_mid + ( chord_tip - chord_mid ) * ( rf - 0.60 ) / 0.40;
        };

        const double R = std::max( 0.02, 0.5 * diameter_m );
        const double beta34 = std::atan( std::max( 0.01, pitch_m ) / std::max( 2.0 * kPi * 0.75 * R, 1e-5 ) ) * 180.0 / kPi;
        const double pre_rad = precone_deg * kPi / 180.0;
        const double coax_dx = coaxial ? std::max( 0.18, std::min( 0.95, coax_spacing_m / R ) ) : 0.0;
        const double x_shift = coaxial ? -0.35 * coax_dx : -0.06;
        const int B = std::max( 2, std::min( 12, blades ) );
        const double r_hub = 0.155;

        // 统一三维图元队列（支持曲面片与三维尾迹涡丝按真实空间深度统一交织遮挡）
        struct Prim3D
        {
            bool is_line = false;
            Gdiplus::PointF pts[4];
            int npts = 4;
            double depth = 0.0;
            Gdiplus::Color fill;
            Gdiplus::Color edge;
            float width = 0.55f;
        };
        std::vector<Prim3D> prims;
        prims.reserve( static_cast<size_t>( ( coaxial ? 620 : 400 ) + B * ( coaxial ? 400 : 200 ) ) );

        const P3 sun_dir = p_norm( { -0.45, -0.38, 0.81 } );
        const P3 view_dir = p_norm( { -sy * cp, -cy * cp, sp } );
        const P3 half_vec = p_norm( p_add( sun_dir, view_dir ) );

        auto push_quad = [&]( P3 p0, P3 p1, P3 p2, P3 p3, P3 hint,
                              int br, int bg, int bb,
                              double shininess, double spec_str,
                              uchar edge_a = 65, float edge_w = 0.48f, uchar fill_a = 255 )
        {
            P3 n = p_norm( p_cross( p_sub( p1, p0 ), p_sub( p3, p0 ) ) );
            if ( p_dot( n, hint ) < 0.0 ) n = p_mul( n, -1.0 );
            const double diff = std::max( 0.0, p_dot( n, sun_dir ) );
            const double hemi = 0.5 + 0.5 * n.z;
            const double spec = ( shininess > 0.0 )
                ? std::pow( std::max( 0.0, p_dot( n, half_vec ) ), shininess ) * spec_str
                : 0.0;
            const double lit = 0.30 + 0.24 * hemi + 0.52 * diff;

            const int r = static_cast<int>( ClampD( std::round( br * lit + 255.0 * spec ), 0.0, 255.0 ) );
            const int g = static_cast<int>( ClampD( std::round( bg * lit + 250.0 * spec ), 0.0, 255.0 ) );
            const int b = static_cast<int>( ClampD( std::round( bb * lit + 255.0 * spec ), 0.0, 255.0 ) );

            Prim3D pr;
            pr.is_line = false;
            pr.npts = 4;
            double d0, d1, d2, d3;
            pr.pts[0] = proj( p0, d0 );
            pr.pts[1] = proj( p1, d1 );
            pr.pts[2] = proj( p2, d2 );
            pr.pts[3] = proj( p3, d3 );
            pr.depth = 0.25 * ( d0 + d1 + d2 + d3 );
            pr.fill = Gdiplus::Color( fill_a, static_cast<BYTE>( r ), static_cast<BYTE>( g ), static_cast<BYTE>( b ) );
            pr.edge = Gdiplus::Color( edge_a,
                                      static_cast<BYTE>( ClampD( r * 0.72 + 28.0, 0.0, 255.0 ) ),
                                      static_cast<BYTE>( ClampD( g * 0.76 + 32.0, 0.0, 255.0 ) ),
                                      static_cast<BYTE>( ClampD( b * 0.80 + 38.0, 0.0, 255.0 ) ) );
            pr.width = edge_w;
            prims.push_back( pr );
        };

        auto push_line3d = [&]( P3 a, P3 b, Gdiplus::Color col, float w_px )
        {
            Prim3D pr;
            pr.is_line = true;
            pr.npts = 2;
            double d0, d1;
            pr.pts[0] = proj( a, d0 );
            pr.pts[1] = proj( b, d1 );
            pr.depth = 0.5 * ( d0 + d1 );
            pr.fill = col;
            pr.width = w_px;
            prims.push_back( pr );
        };

        // 旋转体通用网格构造器（用于三维流线整流锥、桨毂桶身、共轴套轴与后置电机罩）
        auto add_revolved_body = [&]( const std::vector<std::pair<double, double>>& x_r_prof,
                                      int br, int bg, int bb, double shin, double spec_s, int n_circ = 28 )
        {
            if ( x_r_prof.size() < 2 ) return;
            for ( size_t i = 0; i + 1 < x_r_prof.size(); ++i )
            {
                const double x0 = x_r_prof[i].first, r0 = std::max( 0.002, x_r_prof[i].second );
                const double x1 = x_r_prof[i + 1].first, r1 = std::max( 0.002, x_r_prof[i + 1].second );
                const double dr = r1 - r0, dx = x1 - x0;
                for ( int k = 0; k < n_circ; ++k )
                {
                    const double a0 = 2.0 * kPi * k / n_circ;
                    const double a1 = 2.0 * kPi * ( k + 1 ) / n_circ;
                    const double am = 0.5 * ( a0 + a1 );
                    const P3 p0{ x0, r0 * std::cos( a0 ), r0 * std::sin( a0 ) };
                    const P3 p1{ x0, r0 * std::cos( a1 ), r0 * std::sin( a1 ) };
                    const P3 p2{ x1, r1 * std::cos( a1 ), r1 * std::sin( a1 ) };
                    const P3 p3{ x1, r1 * std::cos( a0 ), r1 * std::sin( a0 ) };
                    const P3 hint = p_norm( { -dr, dx * std::cos( am ), dx * std::sin( am ) } );
                    push_quad( p0, p1, p2, p3, hint, br, bg, bb, shin, spec_s, 18, 0.35f );
                }
            }
        };

        // 1) 三维抛物线整流桨毂锥 + 桨毂座 + 电机外转子/共轴传动套轴
        {
            // 前整流鼻锥 (-X 迎风侧尖拱流线体)
            std::vector<std::pair<double, double>> spinner_prof;
            const double x_sp_tip = x_shift - 0.25;
            const double x_sp_base = x_shift - 0.045;
            for ( int i = 0; i <= 8; ++i )
            {
                const double u = static_cast<double>( i ) / 8.0;
                const double rr = r_hub * std::pow( std::sin( 0.5 * kPi * u ), 0.68 );
                spinner_prof.push_back( { x_sp_tip + u * ( x_sp_base - x_sp_tip ), rr } );
            }
            add_revolved_body( spinner_prof, 212, 222, 235, 38.0, 0.55, 28 );

            // 前桨毂夹持环
            add_revolved_body( { { x_sp_base, r_hub }, { x_shift + 0.050, r_hub }, { x_shift + 0.058, 0.88 * r_hub } },
                               78, 92, 112, 26.0, 0.32, 28 );

            if ( coaxial )
            {
                // 共轴反向传动不锈钢内轴 + 后桨毂环 + 尾部流线整流锥
                const double x_r2 = x_shift + coax_dx;
                add_revolved_body( { { x_shift + 0.050, 0.42 * r_hub }, { x_r2 - 0.050, 0.42 * r_hub } },
                                   165, 178, 196, 40.0, 0.50, 20 );
                add_revolved_body( { { x_r2 - 0.052, 0.88 * r_hub }, { x_r2 - 0.044, r_hub },
                                     { x_r2 + 0.048, r_hub }, { x_r2 + 0.056, 0.90 * r_hub } },
                                   78, 92, 112, 26.0, 0.32, 28 );
                std::vector<std::pair<double, double>> tail_prof;
                for ( int i = 0; i <= 6; ++i )
                {
                    const double u = static_cast<double>( i ) / 6.0;
                    const double rr = 0.90 * r_hub * std::cos( 0.5 * kPi * u * 0.96 );
                    tail_prof.push_back( { x_r2 + 0.056 + u * 0.19, rr } );
                }
                add_revolved_body( tail_prof, 100, 116, 139, 30.0, 0.36, 28 );
            }
            else
            {
                // 单桨无刷电机外转子金属壳体与后锥罩
                add_revolved_body( { { x_shift + 0.058, 0.92 * r_hub }, { x_shift + 0.145, 0.90 * r_hub },
                                     { x_shift + 0.195, 0.62 * r_hub }, { x_shift + 0.220, 0.02 * r_hub } },
                                   52, 65, 84, 28.0, 0.35, 28 );
            }
        }

        // 2) 闭合三维翼型扭转弯刀桨叶（13 径向站位含圆柱桨根过渡与椭圆圆滑叶尖 × 4 弦向弧面段）
        auto add_rotor_blades_3d = [&]( double x_off, double sdir, double phase0,
                                        int ur, int ug, int ub, int lr, int lg, int lb )
        {
            static const double kRGrid[13] = {
                0.135, 0.175, 0.22, 0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.88, 0.94, 0.98, 1.00
            };
            static const double kUCh[5] = { 0.00, 0.15, 0.42, 0.72, 1.00 };

            for ( int b_idx = 0; b_idx < B; ++b_idx )
            {
                const double th0 = phase0 + sdir * spin_angle + 2.0 * kPi * b_idx / B;
                P3 up_grid[13][5];
                P3 lo_grid[13][5];
                P3 n_hint_up[13];

                for ( int ir = 0; ir < 13; ++ir )
                {
                    const double rf = kRGrid[ir];
                    const double t01 = ClampD( ( rf - 0.20 ) / 0.80, 0.0, 1.0 );

                    // 叶根圆形柄部平滑过渡 (0.135..0.22) + 叶尖椭圆圆角收拢 (0.90..1.00)
                    double cr = std::max( 0.018, std::min( 0.46, interp_base_c( rf ) * chord_mult( rf ) ) );
                    if ( rf < 0.20 )
                    {
                        const double s_shank = ( rf - 0.135 ) / 0.065;
                        cr = 0.046 * ( 1.0 - s_shank ) + cr * s_shank;
                    }
                    double tip_round = 1.0;
                    if ( rf > 0.91 )
                    {
                        const double u_tip = ( rf - 0.91 ) / 0.09;
                        tip_round = std::sqrt( std::max( 0.06, 1.0 - 0.94 * u_tip * u_tip ) );
                        cr *= tip_round;
                    }

                    const double tc_base = ( 0.24 * ( 1.0 - 0.68 * t01 ) )
                                         * ( thick_root + ( thick_tip - thick_root ) * t01 );
                    const double tc_loc = ( rf < 0.20 )
                        ? ( 0.55 * ( 1.0 - ( rf - 0.135 ) / 0.065 ) + tc_base * ( ( rf - 0.135 ) / 0.065 ) )
                        : ClampD( tc_base, 0.05, 0.48 );
                    const double camber_loc = ( prop_type_idx == 2 ? 0.004 : 0.032 ) * ( 1.0 - 0.45 * t01 )
                                            * ClampD( ( rf - 0.14 ) / 0.10, 0.0, 1.0 );

                    const double rk = ( rake_root + ( rake_tip - rake_root ) * t01 ) * ( rf / 1.0 );
                    const double sw = ( sweep_root + ( sweep_tip - sweep_root ) * t01 ) * sdir
                                    + ( rf > 0.91 ? 0.012 * sdir * ( ( rf - 0.91 ) / 0.09 ) : 0.0 );
                    const double sk = ( skew_root + ( skew_tip - skew_root ) * t01 ) * kPi / 180.0 * sdir;
                    const double tw_base = ( prop_type_idx == 2 ? 8.0 : 22.0 ) * ( 0.75 - std::max( 0.20, rf ) ) / 0.55;
                    const double tw_off = twist_root + ( twist_tip - twist_root ) * t01;
                    const double tw = ClampD( beta34 + tw_base + tw_off, 4.0, 68.0 ) * kPi / 180.0;

                    const double th = th0 + sk + sw / std::max( rf, 0.18 );
                    const double r_eff = rf * std::cos( pre_rad );
                    const P3 center_pt{
                        x_off + rk + rf * std::sin( pre_rad ),
                        r_eff * std::cos( th ),
                        r_eff * std::sin( th )
                    };

                    // 旋转切向与叶素弦向/法向局部正交基（前缘朝旋转迎风方向，吸力面朝 -X 推力侧）
                    const P3 e_rad{ std::sin( pre_rad ), std::cos( pre_rad ) * std::cos( th ), std::cos( pre_rad ) * std::sin( th ) };
                    const P3 e_tan{ 0.0, -std::sin( th ) * sdir, std::cos( th ) * sdir }; // 桨叶运动前进方向
                    // 从前缘 (LE, uc=0) 到后缘 (TE, uc=1) 向量：逆旋转切向 (-e_tan) 且向下游 (+X) 倾斜 tw
                    // 当存在预锥角时对 e_rad 做 Gram-Schmidt 正交化，避免弦向与展向不垂直
                    const P3 e_chord_raw{ std::sin( tw ), -std::cos( tw ) * e_tan.y, -std::cos( tw ) * e_tan.z };
                    const P3 e_chord = p_norm( p_sub( e_chord_raw, p_mul( e_rad, p_dot( e_chord_raw, e_rad ) ) ) );
                    // 吸力面法向（朝上游 -X 迎风吸力侧）
                    P3 e_suction = p_norm( p_cross( e_chord, e_rad ) );
                    if ( e_suction.x > 0.0 ) e_suction = p_mul( e_suction, -1.0 );
                    n_hint_up[ir] = e_suction;

                    for ( int ic = 0; ic < 5; ++ic )
                    {
                        const double uc = kUCh[ic];
                        const double yt = 5.0 * tc_loc * (
                            0.2969 * std::sqrt( std::max( 0.0, uc ) )
                            - 0.1260 * uc - 0.3516 * uc * uc
                            + 0.2843 * uc * uc * uc - 0.1032 * uc * uc * uc * uc );
                        const double yc = camber_loc * 4.0 * uc * ( 1.0 - uc );
                        // 以 0.38c 为变距俯仰轴基准
                        const P3 chord_pt = p_add( center_pt, p_mul( e_chord, ( uc - 0.38 ) * cr ) );
                        up_grid[ir][ic] = p_add( chord_pt, p_mul( e_suction, ( yc + yt ) * cr ) );
                        lo_grid[ir][ic] = p_add( chord_pt, p_mul( e_suction, ( yc - yt ) * cr ) );
                    }
                }

                for ( int ir = 0; ir < 12; ++ir )
                {
                    const P3 h_up = p_norm( p_add( n_hint_up[ir], n_hint_up[ir + 1] ) );
                    const P3 h_lo = p_mul( h_up, -1.0 );
                    for ( int ic = 0; ic < 4; ++ic )
                    {
                        // 前缘抗冲蚀金属高光窄带 (ic == 0)
                        const bool is_le = ( ic == 0 && kRGrid[ir] >= 0.22 );
                        const int cur_ur = is_le ? std::min( 255, ur + 75 ) : ur;
                        const int cur_ug = is_le ? std::min( 255, ug + 48 ) : ug;
                        const int cur_ub = is_le ? std::min( 255, ub + 20 ) : ub;
                        const double shin_u = is_le ? 38.0 : 26.0;
                        const double spec_u = is_le ? 0.48 : 0.32;

                        push_quad( up_grid[ir][ic], up_grid[ir + 1][ic],
                                   up_grid[ir + 1][ic + 1], up_grid[ir][ic + 1],
                                   h_up, cur_ur, cur_ug, cur_ub, shin_u, spec_u, 42, 0.42f );

                        push_quad( lo_grid[ir][ic], lo_grid[ir][ic + 1],
                                   lo_grid[ir + 1][ic + 1], lo_grid[ir + 1][ic],
                                   h_lo, lr, lg, lb, 16.0, 0.16, 38, 0.38f );
                    }
                }
                // 叶尖闭合端盖
                for ( int ic = 0; ic < 4; ++ic )
                {
                    const P3 tip_out = p_norm( p_sub( up_grid[12][2], up_grid[10][2] ) );
                    push_quad( up_grid[12][ic], up_grid[12][ic + 1],
                               lo_grid[12][ic + 1], lo_grid[12][ic],
                               tip_out, lr, lg, lb, 20.0, 0.22, 70, 0.45f );
                }
            }
        };

        add_rotor_blades_3d( x_shift, 1.0, 0.0, 48, 184, 246, 22, 112, 176 );
        if ( coaxial )
        {
            add_rotor_blades_3d( x_shift + coax_dx, -1.0, kPi / B, 249, 144, 56, 186, 86, 22 );
        }

        // 3) 真实空间深度排序的 BEMT 收缩螺旋叶尖涡带 + 毂涡流线
        if ( show_wake )
        {
            const double pitch_ratio = ClampD( pitch_m / std::max( diameter_m, 0.05 ), 0.30, 1.45 );
            const double axial_len = 1.15 + 0.55 * pitch_ratio;
            auto add_wake_3d = [&]( double x_off, double sdir, double phase0,
                                    int cr_w, int cg_w, int cb_w )
            {
                for ( int b_idx = 0; b_idx < B; ++b_idx )
                {
                    const double sk_tip = skew_tip * kPi / 180.0 * sdir;
                    const double sw_tip = sweep_tip * sdir + 0.012 * sdir;
                    const double az0 = phase0 + sdir * spin_angle + 2.0 * kPi * b_idx / B + sk_tip + sw_tip;
                    const int nseg = 44;
                    for ( int k = 0; k < nseg; ++k )
                    {
                        const double u0 = static_cast<double>( k ) / nseg;
                        const double u1 = static_cast<double>( k + 1 ) / nseg;
                        const double a0 = az0 - sdir * u0 * 2.0 * kPi * 1.45;
                        const double a1 = az0 - sdir * u1 * 2.0 * kPi * 1.45;
                        // BEMT 滑流收缩曲线 r(u) = R * (0.82 + 0.18 * exp(-3.2 * u))
                        const double r0 = std::cos( pre_rad ) * ( 0.81 + 0.19 * std::exp( -3.2 * u0 ) );
                        const double r1 = std::cos( pre_rad ) * ( 0.81 + 0.19 * std::exp( -3.2 * u1 ) );
                        const double x0 = x_off + std::sin( pre_rad ) + rake_tip + u0 * axial_len;
                        const double x1 = x_off + std::sin( pre_rad ) + rake_tip + u1 * axial_len;
                        const P3 p0{ x0, r0 * std::cos( a0 ), r0 * std::sin( a0 ) };
                        const P3 p1{ x1, r1 * std::cos( a1 ), r1 * std::sin( a1 ) };

                        const double fade = std::pow( 1.0 - u0, 1.25 );
                        const BYTE a_glow = static_cast<BYTE>( ClampD( std::round( 68.0 * fade ), 8.0, 90.0 ) );
                        const BYTE a_core = static_cast<BYTE>( ClampD( std::round( 215.0 * fade ), 18.0, 230.0 ) );
                        push_line3d( p0, p1, Gdiplus::Color( a_glow, static_cast<BYTE>( cr_w ), static_cast<BYTE>( cg_w ), static_cast<BYTE>( cb_w ) ),
                                     static_cast<float>( 3.4 - 1.8 * u0 ) );
                        push_line3d( p0, p1, Gdiplus::Color( a_core,
                                                             static_cast<BYTE>( std::min( 255, cr_w + 55 ) ),
                                                             static_cast<BYTE>( std::min( 255, cg_w + 45 ) ),
                                                             static_cast<BYTE>( std::min( 255, cb_w + 35 ) ) ),
                                     static_cast<float>( 1.55 - 0.75 * u0 ) );
                    }
                }
                // 中心尾流诱导毂涡螺旋线
                for ( int k = 0; k < 28; ++k )
                {
                    const double u0 = static_cast<double>( k ) / 28.0;
                    const double u1 = static_cast<double>( k + 1 ) / 28.0;
                    const double a0 = phase0 + sdir * ( spin_angle - u0 * 2.0 * kPi * 1.8 );
                    const double a1 = phase0 + sdir * ( spin_angle - u1 * 2.0 * kPi * 1.8 );
                    const double rh = 0.065 * ( 1.0 - 0.35 * u0 );
                    const double x_start = coaxial ? ( x_shift + coax_dx + 0.22 ) : ( x_shift + 0.20 );
                    if ( x_off < x_shift + 0.01 && coaxial ) break;
                    const P3 p0{ x_start + u0 * ( axial_len * 0.85 ), rh * std::cos( a0 ), rh * std::sin( a0 ) };
                    const P3 p1{ x_start + u1 * ( axial_len * 0.85 ), rh * std::cos( a1 ), rh * std::sin( a1 ) };
                    const BYTE ah = static_cast<BYTE>( ClampD( std::round( 125.0 * ( 1.0 - u0 ) ), 10.0, 140.0 ) );
                    push_line3d( p0, p1, Gdiplus::Color( ah, 148, 197, 253 ), 1.0f );
                }
            };
            add_wake_3d( x_shift, 1.0, 0.0, 38, 178, 245 );
            if ( coaxial )
            {
                add_wake_3d( x_shift + coax_dx, -1.0, kPi / B, 249, 135, 48 );
            }
        }

        // GDI+ 2x 超采样渲染输出（复用持久离屏画布，避免每帧重建 DIB）
        if ( !m_Canvas || m_Canvas->lw != iw || m_Canvas->lh != ih )
        {
            m_Canvas = std::make_unique<AaCanvas2x>( iw, ih );
        }
        AaCanvas2x& cv = *m_Canvas;
        if ( cv.Valid() )
        {
            cv.FillVGrad( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( ih ),
                          Gdiplus::Color( 255, 10, 17, 34 ),
                          Gdiplus::Color( 255, 19, 32, 56 ) );

            for ( int gx = 30; gx < iw; gx += 30 )
                cv.Line( static_cast<float>( gx ), 0.0f, static_cast<float>( gx ), static_cast<float>( ih ),
                         Gdiplus::Color( 45, 51, 65, 85 ), 0.6f );
            for ( int gy = 30; gy < ih; gy += 30 )
                cv.Line( 0.0f, static_cast<float>( gy ), static_cast<float>( iw ), static_cast<float>( gy ),
                         Gdiplus::Color( 45, 51, 65, 85 ), 0.6f );

            // 旋转盘面透视基准环与下游滑流收缩截面环
            auto draw_ring_3d = [&]( double x_off, double rad_r, Gdiplus::Color col, float w_px, bool dashed )
            {
                std::vector<Gdiplus::PointF> rpts;
                rpts.reserve( 48 );
                for ( int k = 0; k < 48; ++k )
                {
                    const double a = 2.0 * kPi * k / 48.0;
                    double d = 0.0;
                    rpts.push_back( proj( { x_off, rad_r * std::cos( a ), rad_r * std::sin( a ) }, d ) );
                }
                cv.Polyline( rpts, col, w_px, true, dashed );
            };
            draw_ring_3d( x_shift, 1.0, Gdiplus::Color( 125, 56, 189, 248 ), 0.95f, true );
            draw_ring_3d( x_shift, 0.75, Gdiplus::Color( 60, 100, 116, 139 ), 0.65f, true );
            if ( coaxial )
            {
                draw_ring_3d( x_shift + coax_dx, 1.0, Gdiplus::Color( 125, 251, 146, 60 ), 0.95f, true );
            }
            if ( show_wake )
            {
                draw_ring_3d( x_shift + coax_dx + 0.85, 0.83, Gdiplus::Color( 55, 71, 85, 105 ), 0.7f, true );
            }

            // 滑流中心轴线指示（底层）
            {
                double d0 = 0.0, d1 = 0.0;
                const auto p_wk0 = proj( { x_shift + coax_dx + 0.20, 0.0, 0.0 }, d0 );
                const auto p_wk1 = proj( { x_shift + coax_dx + 1.24, 0.0, 0.0 }, d1 );
                cv.Line( p_wk0.X, p_wk0.Y, p_wk1.X, p_wk1.Y, Gdiplus::Color( 165, 248, 113, 113 ), 1.2f, true, 4.0f, 3.0f );
            }

            // 由远及近统一绘制三维桨毂、三维翼型桨叶与螺旋尾迹涡带
            std::sort( prims.begin(), prims.end(),
                       []( const Prim3D& a, const Prim3D& b ) { return a.depth > b.depth; } );
            for ( const auto& pr : prims )
            {
                if ( pr.is_line )
                {
                    cv.Line( pr.pts[0].X, pr.pts[0].Y, pr.pts[1].X, pr.pts[1].Y, pr.fill, pr.width );
                }
                else
                {
                    cv.PolyRaw( pr.pts, pr.npts, pr.fill, pr.edge, pr.width );
                }
            }

            // 迎风侧推力矢量箭头（起点位于整流鼻锥尖端前方，绝不压在整流锥上）
            float th_ux = -1.0f, th_uy = 0.0f;
            Gdiplus::PointF p_th1_out( 0.0f, 0.0f );
            {
                double d0 = 0.0, d1 = 0.0;
                const auto p_th0 = proj( { x_shift - 0.28, 0.0, 0.0 }, d0 );
                const auto p_th1 = proj( { x_shift - 0.62, 0.0, 0.0 }, d1 );
                p_th1_out = p_th1;
                cv.Line( p_th0.X, p_th0.Y, p_th1.X, p_th1.Y, Gdiplus::Color( 235, 52, 211, 153 ), 1.9f );
                const float dx = p_th1.X - p_th0.X, dy = p_th1.Y - p_th0.Y;
                const float ll = std::sqrt( dx * dx + dy * dy );
                if ( ll > 4.0f )
                {
                    th_ux = dx / ll;
                    th_uy = dy / ll;
                    cv.Poly( { p_th1, { p_th1.X - 6.5f * th_ux + 3.0f * th_uy, p_th1.Y - 6.5f * th_uy - 3.0f * th_ux },
                               { p_th1.X - 6.5f * th_ux - 3.0f * th_uy, p_th1.Y - 6.5f * th_uy + 3.0f * th_ux } },
                             Gdiplus::Color( 245, 52, 211, 153 ), Gdiplus::Color( 245, 52, 211, 153 ), 0.5f );
                }
            }

            cv.BlitHiDpiToFltk( ix, iy );

            // 推力/尾流文字标注
            double dw = 0.0;
            const auto pw = proj( { x_shift + coax_dx + 1.26, 0.0, 0.0 }, dw );
            fl_font( FL_HELVETICA_BOLD, 9 );
            fl_color( fl_rgb_color( 52, 211, 153 ) );
            const int tx = ix + static_cast<int>( std::round( p_th1_out.X + ( th_ux < 0.0f ? -38.0f : 5.0f ) ) );
            const int ty = iy + static_cast<int>( std::round( p_th1_out.Y + 4.0f * th_uy + 3.0f ) );
            fl_draw( "T(推力)", std::max( ix + 4, std::min( ix + iw - 44, tx ) ),
                     std::max( iy + 22, std::min( iy + ih - 14, ty ) ) );
            fl_color( fl_rgb_color( 248, 113, 113 ) );
            fl_draw( "+X(滑流)", std::min( ix + iw - 48, ix + static_cast<int>( std::round( pw.X ) ) + 3 ),
                     std::max( iy + 22, std::min( iy + ih - 14, iy + static_cast<int>( std::round( pw.Y ) ) + 3 ) ) );
        }

        // 顶部/底部 HUD
        fl_font( FL_HELVETICA_BOLD, 11 );
        fl_color( fl_rgb_color( 241, 245, 249 ) );
        const std::string title = "3D 交互预览  D=" + Fmt( diameter_m * 1000.0, 0 ) + "mm  "
                                + std::to_string( blades ) + "叶" + ( coaxial ? " (共轴对转)" : " (单桨)" );
        fl_draw( title.c_str(), ix + 8, iy + 15 );
        fl_font( FL_HELVETICA, 10 );
        fl_color( fl_rgb_color( 148, 163, 184 ) );
        const double yaw_deg = std::fmod( cam_yaw * 180.0 / kPi + 540.0, 360.0 ) - 180.0;
        const double pit_deg = cam_pitch * 180.0 / kPi;
        const std::string cam_s = Fmt( yaw_deg, 0 ) + "°/" + Fmt( pit_deg, 0 ) + "° " + Fmt( cam_zoom, 1 ) + "×";
        fl_draw( cam_s.c_str(), ix + iw - static_cast<int>( fl_width( cam_s.c_str() ) ) - 8, iy + 14 );
        fl_draw( "左键拖动旋转 · 滚轮缩放 · 双击复位", ix + 8, iy + ih - 6 );
        fl_pop_clip();
    }

    void Draw2D()
    {
        fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), fl_rgb_color( 241, 245, 249 ) );
        const int ix = x() + 2, iy = y() + 2, iw = w() - 4, ih = h() - 4;
        if ( iw < 40 || ih < 40 ) return;
        fl_push_clip( ix, iy, iw, ih );

        const float cx = iw * 0.50f;
        const float cy = ih * 0.54f;
        const float rad_px = std::min( iw, ih ) * 0.40f;

        const double* base_c = ( prop_type_idx == 1 ) ? kChordFuel :
                               ( prop_type_idx == 2 ? kChordHeli : kChordElectric );
        auto interp_base_c = [&]( double rf ) -> double
        {
            if ( rf <= kPropRFrac[0] ) return base_c[0] * ( 0.68 + 0.32 * ( rf / kPropRFrac[0] ) );
            if ( rf >= kPropRFrac[9] ) return base_c[9];
            for ( int i = 0; i < 9; ++i )
            {
                if ( rf >= kPropRFrac[i] && rf <= kPropRFrac[i + 1] )
                {
                    const double u = ( rf - kPropRFrac[i] ) / ( kPropRFrac[i + 1] - kPropRFrac[i] );
                    return base_c[i] + u * ( base_c[i + 1] - base_c[i] );
                }
            }
            return base_c[5];
        };
        auto chord_mult = [&]( double rf )
        {
            if ( rf <= 0.20 ) return chord_root;
            if ( rf <= 0.60 ) return chord_root + ( chord_mid - chord_root ) * ( rf - 0.20 ) / 0.40;
            return chord_mid + ( chord_tip - chord_mid ) * ( rf - 0.60 ) / 0.40;
        };

        if ( !m_Canvas || m_Canvas->lw != iw || m_Canvas->lh != ih )
        {
            m_Canvas = std::make_unique<AaCanvas2x>( iw, ih );
        }
        AaCanvas2x& cv = *m_Canvas;
        if ( cv.Valid() )
        {
            cv.FillVGrad( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( ih ),
                          Gdiplus::Color( 255, 248, 251, 255 ),
                          Gdiplus::Color( 255, 238, 244, 251 ) );

            for ( int gx = 16; gx < iw; gx += 16 )
                cv.Line( static_cast<float>( gx ), 18.0f, static_cast<float>( gx ), static_cast<float>( ih ),
                         Gdiplus::Color( 110, 226, 232, 240 ), 0.6f );
            for ( int gy = 26; gy < ih; gy += 16 )
                cv.Line( 0.0f, static_cast<float>( gy ), static_cast<float>( iw ), static_cast<float>( gy ),
                         Gdiplus::Color( 110, 226, 232, 240 ), 0.6f );

            cv.FillRect( 0.0f, 0.0f, static_cast<float>( iw ), 18.0f, Gdiplus::Color( 220, 226, 235, 246 ) );
            cv.Line( 0.0f, 18.0f, static_cast<float>( iw ), 18.0f, Gdiplus::Color( 255, 186, 201, 220 ), 1.0f );

            // 极坐标站位标尺环 (0.25R / 0.50R / 0.75R 基准站位 / 1.00R 叶尖圆)
            for ( float frac : { 0.25f, 0.50f, 0.75f, 1.00f } )
            {
                const bool is_75 = ( std::fabs( frac - 0.75f ) < 0.01f );
                const bool is_tip = ( frac > 0.99f );
                cv.Ellipse( cx, cy, rad_px * frac, rad_px * frac,
                            is_tip ? Gdiplus::Color( 18, 56, 189, 248 ) : Gdiplus::Color( 0, 0, 0, 0 ),
                            is_75 ? Gdiplus::Color( 175, 14, 165, 233 )
                                  : ( is_tip ? Gdiplus::Color( 200, 100, 116, 139 ) : Gdiplus::Color( 110, 180, 195, 212 ) ),
                            is_tip ? 1.1f : 0.8f, !is_tip );
            }
            for ( int deg = 0; deg < 180; deg += 45 )
            {
                const float a = static_cast<float>( deg * kPi / 180.0 );
                cv.Line( cx - rad_px * std::cos( a ), cy - rad_px * std::sin( a ),
                         cx + rad_px * std::cos( a ), cy + rad_px * std::sin( a ),
                         Gdiplus::Color( 95, 180, 195, 212 ), 0.7f );
            }

            auto draw_rotor_2d = [&]( double phase_offset, double sign_dir,
                                      Gdiplus::Color c_fill, Gdiplus::Color c_le, Gdiplus::Color c_edge )
            {
                const int B = std::max( 2, std::min( 12, blades ) );
                static const double kR2D[15] = {
                    0.14, 0.18, 0.23, 0.30, 0.38, 0.46, 0.54, 0.62, 0.70, 0.78, 0.86, 0.92, 0.96, 0.99, 1.00
                };
                for ( int b_idx = 0; b_idx < B; ++b_idx )
                {
                    const double th = phase_offset + sign_dir * spin_angle + 2.0 * kPi * b_idx / B;
                    const double ct = std::cos( th ), st = std::sin( th );
                    std::vector<Gdiplus::PointF> poly, sh_poly, le_strip, qc_line;
                    poly.reserve( 32 );
                    sh_poly.reserve( 32 );

                    auto blade_xy = [&]( double rf, double chord_pos ) -> Gdiplus::PointF
                    {
                        const double t01 = ClampD( ( rf - 0.20 ) / 0.80, 0.0, 1.0 );
                        double cr = std::max( 0.014, std::min( 0.45, interp_base_c( rf ) * chord_mult( rf ) ) );
                        if ( rf < 0.20 ) cr = 0.045 * ( 1.0 - ( rf - 0.14 ) / 0.06 ) + cr * ( ( rf - 0.14 ) / 0.06 );
                        if ( rf > 0.91 )
                        {
                            const double ut = ( rf - 0.91 ) / 0.09;
                            cr *= std::sqrt( std::max( 0.05, 1.0 - 0.95 * ut * ut ) );
                        }
                        const double sw = ( sweep_root + ( sweep_tip - sweep_root ) * t01 ) * sign_dir;
                        const double sk = ( skew_root + ( skew_tip - skew_root ) * t01 ) * kPi / 180.0 * sign_dir;
                        // 前缘朝旋转方向 (+sign_dir)
                        const double tang = sw + rf * std::sin( sk ) * 0.45 + sign_dir * ( 0.38 - chord_pos ) * cr;
                        const double wx = ( rf * ct - tang * st ) * rad_px;
                        const double wy = ( rf * st + tang * ct ) * rad_px;
                        return Gdiplus::PointF( cx + static_cast<float>( wx ), cy - static_cast<float>( wy ) );
                    };

                    for ( int i = 0; i < 15; ++i )
                    {
                        const auto pt = blade_xy( kR2D[i], 0.0 );
                        poly.push_back( pt );
                        sh_poly.push_back( { pt.X + 2.0f, pt.Y + 2.5f } );
                        qc_line.push_back( blade_xy( kR2D[i], 0.25 ) );
                        if ( kR2D[i] >= 0.20 ) le_strip.push_back( pt );
                    }
                    for ( int i = 14; i >= 0; --i )
                    {
                        const auto pt = blade_xy( kR2D[i], 1.0 );
                        poly.push_back( pt );
                        sh_poly.push_back( { pt.X + 2.0f, pt.Y + 2.5f } );
                    }
                    for ( int i = 14; i >= 0; --i )
                    {
                        if ( kR2D[i] >= 0.20 ) le_strip.push_back( blade_xy( kR2D[i], 0.16 ) );
                    }

                    cv.Poly( sh_poly, Gdiplus::Color( 24, 15, 23, 42 ), Gdiplus::Color( 0, 0, 0, 0 ), 0.0f );
                    cv.Poly( poly, c_fill, c_edge, 1.2f );
                    if ( le_strip.size() >= 6 )
                        cv.Poly( le_strip, c_le, Gdiplus::Color( 0, 0, 0, 0 ), 0.0f );
                    cv.Polyline( qc_line, Gdiplus::Color( 165, 2, 132, 199 ), 0.8f, false, true );
                }
            };

            if ( coaxial )
            {
                draw_rotor_2d( kPi / std::max( 2, blades ), -1.0,
                               Gdiplus::Color( 225, 254, 215, 170 ),
                               Gdiplus::Color( 140, 251, 146, 60 ),
                               Gdiplus::Color( 255, 194, 65, 12 ) );
            }
            draw_rotor_2d( 0.0, 1.0,
                           Gdiplus::Color( 235, 186, 220, 254 ),
                           Gdiplus::Color( 145, 96, 165, 250 ),
                           Gdiplus::Color( 255, 29, 78, 216 ) );

            // 机械加工感桨毂法兰盘 + 螺栓圈 + 整流中心盖
            const float hr = std::max( 7.0f, rad_px * 0.155f );
            cv.Circle( cx, cy, hr, Gdiplus::Color( 255, 71, 85, 105 ),
                       Gdiplus::Color( 255, 30, 41, 59 ), 1.3f );
            for ( int k = 0; k < 6; ++k )
            {
                const float ba = static_cast<float>( 2.0 * kPi * k / 6.0 + spin_angle );
                cv.Circle( cx + 0.66f * hr * std::cos( ba ), cy - 0.66f * hr * std::sin( ba ),
                           std::max( 1.1f, 0.11f * hr ), Gdiplus::Color( 230, 203, 213, 225 ) );
            }
            cv.Circle( cx, cy, 0.36f * hr, Gdiplus::Color( 255, 226, 232, 240 ),
                       Gdiplus::Color( 255, 51, 65, 85 ), 1.0f );

            cv.BlitHiDpiToFltk( ix, iy );
        }

        fl_font( FL_HELVETICA_BOLD, 10 );
        fl_color( fl_rgb_color( 15, 23, 42 ) );
        std::string label = "盘面 2D 工程视图  D=" + Fmt( diameter_m * 1000.0, 0 ) + "mm  " +
                            std::to_string( blades ) + "叶" + ( coaxial ? " (共轴对转)" : " (单桨)" );
        fl_draw( label.c_str(), ix + 6, iy + 13 );
        fl_font( FL_HELVETICA, 9 );
        fl_color( fl_rgb_color( 2, 132, 199 ) );
        fl_draw( "蓝虚圆=0.75R基准站位", ix + iw - 106, iy + ih - 5 );
        fl_pop_clip();
    }
};

// ===========================================================================
// 原生 FLTK 内嵌螺旋桨动画播放器窗口（播放 prop_anim_preview.bin，绝不弹网页）
// ===========================================================================
class PropellerAnimPlayerWindow : public Fl_Double_Window
{
public:
    static PropellerAnimPlayerWindow* GetInstance()
    {
        static PropellerAnimPlayerWindow* s_win = nullptr;
        if ( !s_win ) s_win = new PropellerAnimPlayerWindow();
        return s_win;
    }

    bool LoadAndShow( const std::string& bin_path, const std::string& mp4_path, const std::string& gif_path )
    {
        StopTimer();
        m_Mp4Path = mp4_path;
        m_GifPath = gif_path;
        m_Frames.clear();
        if ( m_Canvas ) m_Canvas->InvalidateCache();
        m_FrameW = 0;
        m_FrameH = 0;

        std::ifstream in( WidenUtf8( bin_path ), std::ios::binary | std::ios::ate );
        if ( !in ) return false;
        const std::streampos file_size_pos = in.tellg();
        if ( file_size_pos < 12 ) return false;
        const uint64_t file_size = static_cast<uint64_t>( file_size_pos );
        in.seekg( 0, std::ios::beg );

        uint32_t hdr[3] = { 0, 0, 0 };
        in.read( reinterpret_cast<char*>( hdr ), sizeof( hdr ) );
        const uint32_t n = hdr[0], fw = hdr[1], fh = hdr[2];
        if ( !in || n == 0 || n > 240 || fw < 64 || fw > 1920 || fh < 64 || fh > 1200 ) return false;
        const uint64_t stride64 = static_cast<uint64_t>( fw ) * static_cast<uint64_t>( fh ) * 3ULL;
        const uint64_t max_bytes = 256ULL * 1024ULL * 1024ULL;
        if ( stride64 == 0 || static_cast<uint64_t>( n ) > max_bytes / stride64 ) return false;
        const uint64_t total_bytes = stride64 * static_cast<uint64_t>( n );
        if ( file_size < 12ULL + total_bytes ) return false;

        const size_t stride = static_cast<size_t>( stride64 );
        try
        {
            m_Frames.resize( n );
            for ( uint32_t i = 0; i < n; ++i )
            {
                m_Frames[i].resize( stride );
                in.read( reinterpret_cast<char*>( m_Frames[i].data() ), static_cast<std::streamsize>( stride ) );
                if ( !in )
                {
                    m_Frames.clear();
                    return false;
                }
            }
        }
        catch ( const std::bad_alloc& )
        {
            m_Frames.clear();
            return false;
        }
        if ( m_Frames.empty() ) return false;
        m_FrameW = static_cast<int>( fw );
        m_FrameH = static_cast<int>( fh );
        m_Index = 0;
        m_Slider->bounds( 1.0, static_cast<double>( m_Frames.size() ) );
        m_Slider->step( 1.0 );
        m_Slider->value( 1.0 );
        std::string info = "已载入 " + std::to_string( m_Frames.size() ) + " 帧 ("
                         + std::to_string( m_FrameW ) + "×" + std::to_string( m_FrameH ) + ")";
        if ( !m_Mp4Path.empty() && !m_GifPath.empty() ) info += "  |  已同步导出 MP4 / GIF";
        else if ( !m_Mp4Path.empty() ) info += "  |  已同步导出 MP4";
        else if ( !m_GifPath.empty() ) info += "  |  已同步导出 GIF";
        else info += "  |  仅内嵌帧";
        if ( m_FolderBtn )
        {
            if ( !m_Mp4Path.empty() || !m_GifPath.empty() ) m_FolderBtn->activate();
            else m_FolderBtn->deactivate();
        }
        m_InfoBox->copy_label( info.c_str() );
        ShowFrame( 0 );
        show();
        StartTimer();
        return true;
    }

private:
    class FrameCanvas : public Fl_Widget
    {
    public:
        FrameCanvas( int X, int Y, int W, int H ) : Fl_Widget( X, Y, W, H ) {}
        const unsigned char* rgb = nullptr;
        int fw = 0, fh = 0;

        void InvalidateCache()
        {
            m_ScaledCache.reset();
            m_CachedRgb = nullptr;
            m_CachedFw = m_CachedFh = m_CachedIw = m_CachedIh = 0;
        }

        void draw() override
        {
            fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), FL_WHITE );
            if ( !rgb || fw <= 0 || fh <= 0 ) return;
            const int ix = x() + 2, iy = y() + 2;
            const int iw = w() - 4, ih = h() - 4;
            if ( iw <= 0 || ih <= 0 ) return;
            if ( fw == iw && fh == ih )
            {
                Fl_RGB_Image img( rgb, fw, fh, 3 );
                img.draw( ix, iy );
            }
            else
            {
                if ( !m_ScaledCache || m_CachedRgb != rgb || m_CachedFw != fw ||
                     m_CachedFh != fh || m_CachedIw != iw || m_CachedIh != ih )
                {
                    Fl_RGB_Image img( rgb, fw, fh, 3 );
                    m_ScaledCache.reset( img.copy( iw, ih ) );
                    m_CachedRgb = rgb;
                    m_CachedFw = fw;
                    m_CachedFh = fh;
                    m_CachedIw = iw;
                    m_CachedIh = ih;
                }
                if ( m_ScaledCache ) m_ScaledCache->draw( ix, iy );
            }
        }

    private:
        std::unique_ptr<Fl_Image> m_ScaledCache;
        const unsigned char* m_CachedRgb = nullptr;
        int m_CachedFw = 0, m_CachedFh = 0, m_CachedIw = 0, m_CachedIh = 0;
    };

    PropellerAnimPlayerWindow()
        : Fl_Double_Window( 676, 536, "OpenVSP AI V3.1 · 螺旋桨三维旋转与尾迹动画播放器（原生内嵌）" )
    {
        begin();
        m_InfoBox = new Fl_Box( 14, 8, 648, 20, "就绪" );
        m_InfoBox->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        m_InfoBox->labelsize( 12 );
        m_InfoBox->labelfont( FL_HELVETICA_BOLD );

        m_Canvas = new FrameCanvas( 16, 32, 644, 446 );

        m_PlayBtn = new Fl_Button( 16, 488, 76, 28, "⏸ 暂停" );
        m_PlayBtn->labelsize( 12 );
        m_PlayBtn->callback( PlayCB, this );

        m_ResetBtn = new Fl_Button( 98, 488, 62, 28, "↺ 重置" );
        m_ResetBtn->labelsize( 12 );
        m_ResetBtn->callback( ResetCB, this );

        m_Slider = new Fl_Hor_Value_Slider( 166, 488, 224, 28 );
        m_Slider->textsize( 11 );
        m_Slider->when( FL_WHEN_CHANGED );
        m_Slider->callback( SliderCB, this );

        m_FpsChoice = new Fl_Choice( 396, 488, 86, 28 );
        m_FpsChoice->textsize( 11 );
        m_FpsChoice->add( "6 FPS" );
        m_FpsChoice->add( "12 FPS" );
        m_FpsChoice->add( "20 FPS" );
        m_FpsChoice->value( 1 );

        m_FolderBtn = new Fl_Button( 488, 488, 108, 28, "打开动画目录" );
        m_FolderBtn->labelsize( 11 );
        m_FolderBtn->callback( FolderCB, this );

        m_CloseBtn = new Fl_Button( 602, 488, 58, 28, "关闭" );
        m_CloseBtn->labelsize( 12 );
        m_CloseBtn->callback( CloseCB, this );

        end();
        callback( CloseCB, this );
    }

    double FrameDelay() const
    {
        static const double kFps[3] = { 6.0, 12.0, 20.0 };
        const int idx = std::max( 0, std::min( 2, m_FpsChoice ? m_FpsChoice->value() : 1 ) );
        return 1.0 / kFps[idx];
    }

    void ShowFrame( size_t idx )
    {
        if ( m_Frames.empty() ) return;
        m_Index = idx % m_Frames.size();
        m_Canvas->rgb = m_Frames[m_Index].data();
        m_Canvas->fw = m_FrameW;
        m_Canvas->fh = m_FrameH;
        m_Canvas->redraw();
        if ( m_Slider ) m_Slider->value( static_cast<double>( m_Index + 1 ) );
    }

    void StartTimer()
    {
        m_Playing = true;
        if ( m_PlayBtn ) { m_PlayBtn->label( "⏸ 暂停" ); m_PlayBtn->redraw(); }
        Fl::remove_timeout( TimerCB, this );
        Fl::add_timeout( FrameDelay(), TimerCB, this );
    }

    void StopTimer()
    {
        m_Playing = false;
        Fl::remove_timeout( TimerCB, this );
        if ( m_PlayBtn ) { m_PlayBtn->label( "▶ 播放" ); m_PlayBtn->redraw(); }
    }

    static void TimerCB( void* d )
    {
        auto* w = static_cast<PropellerAnimPlayerWindow*>( d );
        if ( !w || !w->m_Playing || !w->shown() || w->m_Frames.empty() ) return;
        w->ShowFrame( ( w->m_Index + 1 ) % w->m_Frames.size() );
        Fl::repeat_timeout( w->FrameDelay(), TimerCB, w );
    }
    static void PlayCB( Fl_Widget*, void* d )
    {
        auto* w = static_cast<PropellerAnimPlayerWindow*>( d );
        if ( !w ) return;
        if ( w->m_Playing ) w->StopTimer(); else w->StartTimer();
    }
    static void ResetCB( Fl_Widget*, void* d )
    {
        auto* w = static_cast<PropellerAnimPlayerWindow*>( d );
        if ( !w ) return;
        w->StopTimer();
        w->ShowFrame( 0 );
    }
    static void SliderCB( Fl_Widget*, void* d )
    {
        auto* w = static_cast<PropellerAnimPlayerWindow*>( d );
        if ( !w || !w->m_Slider || w->m_Frames.empty() ) return;
        const size_t idx = static_cast<size_t>( std::max( 0.0, std::round( w->m_Slider->value() ) - 1.0 ) );
        w->ShowFrame( std::min( idx, w->m_Frames.size() - 1 ) );
    }
    static void FolderCB( Fl_Widget*, void* d )
    {
        auto* w = static_cast<PropellerAnimPlayerWindow*>( d );
        if ( !w ) return;
        const std::string target = !w->m_Mp4Path.empty() ? w->m_Mp4Path : w->m_GifPath;
        if ( target.empty() ) return;
        const std::wstring arg = L"/select,\"" + WidenUtf8( target ) + L"\"";
        ShellExecuteW( nullptr, L"open", L"explorer.exe", arg.c_str(), nullptr, SW_SHOWNORMAL );
    }
    static void CloseCB( Fl_Widget*, void* d )
    {
        auto* w = static_cast<PropellerAnimPlayerWindow*>( d );
        if ( !w ) return;
        w->StopTimer();
        w->hide();
    }

    Fl_Box* m_InfoBox = nullptr;
    FrameCanvas* m_Canvas = nullptr;
    Fl_Button* m_PlayBtn = nullptr;
    Fl_Button* m_ResetBtn = nullptr;
    Fl_Hor_Value_Slider* m_Slider = nullptr;
    Fl_Choice* m_FpsChoice = nullptr;
    Fl_Button* m_FolderBtn = nullptr;
    Fl_Button* m_CloseBtn = nullptr;

    std::vector<std::vector<unsigned char>> m_Frames;
    int m_FrameW = 0, m_FrameH = 0;
    size_t m_Index = 0;
    bool m_Playing = false;
    std::string m_Mp4Path;
    std::string m_GifPath;
};

// ===========================================================================
// 自定义原生 FLTK 2D 实时预览画布：3. 等比例翼型轮廓对比预览（GDI+ 2x 超采样抗锯齿 + 向心样条光顺，x/y 1:1 尺度）
// ===========================================================================
class AirfoilPreviewWidget : public Fl_Widget
{
public:
    AirfoilPreviewWidget( int X, int Y, int W, int H ) : Fl_Widget( X, Y, W, H ) {}

    std::string title_name = "NACA 2412";
    std::vector<std::pair<double, double>> base_pts;
    std::vector<std::pair<double, double>> mod_pts;
    std::vector<size_t> mod_splits;
    bool show_mod = false;
    bool le_flap = false;
    double le_hinge_x = 0.15;
    bool te_flap = false;
    double te_hinge_x = 0.75;
    double base_thick = 0.12;
    double base_camber = 0.02;

    std::unique_ptr<AaCanvas2x> m_Canvas;

    void draw() override
    {
        fl_draw_box( FL_FLAT_BOX, x(), y(), w(), h(), fl_rgb_color( 244, 248, 252 ) );
        fl_color( fl_rgb_color( 186, 201, 220 ) );
        fl_rect( x(), y(), w(), h() );

        const int ix = x() + 1, iy = y() + 1, iw = w() - 2, ih = h() - 2;
        if ( iw < 32 || ih < 32 ) return;
        fl_push_clip( ix, iy, iw, ih );

        const int top_h = 18;
        const int bot_h = 14;
        const double pad_x = 18.0;
        const double pad_y = 8.0;

        // 严格 1:1 等比例缩放：扫描基准与修型全部顶点（含前后缘襟翼偏转越界范围）
        double xmin = 0.0, xmax = 1.0;
        double ymin = -0.08, ymax = 0.08;
        bool has_pts = false;
        auto scan_bounds = [&]( const std::vector<std::pair<double, double>>& pts )
        {
            for ( const auto& p : pts )
            {
                if ( !std::isfinite( p.first ) || !std::isfinite( p.second ) ) continue;
                if ( !has_pts ) { ymin = p.second; ymax = p.second; has_pts = true; }
                xmin = std::min( xmin, p.first );
                xmax = std::max( xmax, p.first );
                ymin = std::min( ymin, p.second );
                ymax = std::max( ymax, p.second );
            }
        };
        scan_bounds( base_pts );
        if ( show_mod ) scan_bounds( mod_pts );

        const double span_x = std::max( 1.06, ( xmax - xmin ) + 0.06 );
        const double span_y = std::max( 0.19, ( ymax - ymin ) * 1.18 + 0.02 );
        const double plot_h = std::max( 16.0, static_cast<double>( ih - top_h - bot_h ) - 2.0 * pad_y );
        const double scale = std::min( ( iw - 2.0 * pad_x ) / span_x, plot_h / span_y );
        const double x_mid = 0.5 * ( xmin + xmax );
        const double y_mid = 0.5 * ( ymin + ymax );
        const double x0 = 0.5 * iw - x_mid * scale;
        const double y0 = top_h + pad_y + 0.5 * plot_h + y_mid * scale;

        auto px = [&]( double xv ) -> float { return static_cast<float>( x0 + xv * scale ); };
        auto py = [&]( double yv ) -> float { return static_cast<float>( y0 - yv * scale ); };

        // 在实际屏幕像素尺度上执行向心 Catmull-Rom 曲线加密，彻底消除稀疏 .dat 的折线棱角
        const auto smooth_base = SmoothAirfoilLoop( base_pts, {}, scale );
        const auto smooth_mod = show_mod ? SmoothAirfoilLoop( mod_pts, mod_splits, scale )
                                         : std::vector<std::pair<double, double>>();
        const auto& active_sm = ( show_mod && smooth_mod.size() >= 4 ) ? smooth_mod : smooth_base;

        auto to_pointf = [&]( const std::vector<std::pair<double, double>>& src,
                              float dx_off = 0.0f, float dy_off = 0.0f )
        {
            std::vector<Gdiplus::PointF> out;
            out.reserve( src.size() );
            for ( const auto& p : src )
            {
                out.emplace_back( px( p.first ) + dx_off, py( p.second ) + dy_off );
            }
            return out;
        };

        auto is_closed_te = []( const std::vector<std::pair<double, double>>& src ) -> bool
        {
            if ( src.size() < 4 ) return false;
            return std::hypot( src.front().first - src.back().first,
                               src.front().second - src.back().second ) <= 0.08;
        };

        const double major_step = 0.25;
        const double minor_step = ( 0.05 * scale >= 11.0 ) ? 0.05 : 0.10;
        const double gx_min = std::floor( ( -x0 / scale ) / minor_step ) * minor_step;
        const double gx_max = std::ceil( ( ( iw - x0 ) / scale ) / minor_step ) * minor_step;
        const double gy_min = std::floor( ( ( y0 - ih ) / scale ) / minor_step ) * minor_step;
        const double gy_max = std::ceil( ( ( y0 - top_h ) / scale ) / minor_step ) * minor_step;

        if ( !m_Canvas || m_Canvas->lw != iw || m_Canvas->lh != ih )
        {
            m_Canvas = std::make_unique<AaCanvas2x>( iw, ih );
        }
        AaCanvas2x& cv = *m_Canvas;
        if ( cv.Valid() )
        {
            // 工程蓝图浅色渐变背景
            cv.FillVGrad( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( ih ),
                          Gdiplus::Color( 255, 250, 252, 255 ),
                          Gdiplus::Color( 255, 239, 245, 251 ) );

            // 绘图区裁剪，防止网格与图形侵入顶部标题条
            cv.gfx->SetClip( Gdiplus::RectF( 0.0f, static_cast<float>( top_h ),
                                             static_cast<float>( iw ),
                                             static_cast<float>( ih - top_h ) ) );

            // 等比例 1:1 弦长网格（主格 0.25c / 副格 0.05c 或 0.10c，像素中心对齐防发虚）
            auto is_major = [&]( double v ) -> bool
            {
                const double r = v / major_step;
                return std::fabs( r - std::round( r ) ) < 1e-4;
            };
            for ( double gx = gx_min; gx <= gx_max + 1e-6; gx += minor_step )
            {
                const float x_pos = std::floor( px( gx ) ) + 0.5f;
                const bool maj = is_major( gx );
                cv.Line( x_pos, static_cast<float>( top_h ), x_pos, static_cast<float>( ih - bot_h ),
                         maj ? Gdiplus::Color( 185, 198, 211, 226 ) : Gdiplus::Color( 125, 220, 229, 239 ),
                         maj ? 0.9f : 0.65f );
            }
            for ( double gy = gy_min; gy <= gy_max + 1e-6; gy += minor_step )
            {
                const float y_pos = std::floor( py( gy ) ) + 0.5f;
                if ( y_pos > static_cast<float>( ih - bot_h ) ) continue;
                const bool maj = is_major( gy );
                cv.Line( 0.0f, y_pos, static_cast<float>( iw ), y_pos,
                         maj ? Gdiplus::Color( 185, 198, 211, 226 ) : Gdiplus::Color( 125, 220, 229, 239 ),
                         maj ? 0.9f : 0.65f );
            }

            // 弦线 y = 0（细点划线）
            cv.Line( px( std::min( -0.025, xmin - 0.015 ) ), py( 0.0 ),
                     px( std::max( 1.025, xmax + 0.015 ) ), py( 0.0 ),
                     Gdiplus::Color( 205, 100, 116, 139 ), 0.95f, true, 4.5f, 3.0f );

            // 前/后缘襟翼铰链线与转轴点
            std::vector<std::pair<double, double>> base_up, base_lo;
            SplitSurfaces( smooth_base, base_up, base_lo );
            auto draw_hinge = [&]( double hx, Gdiplus::Color col )
            {
                const float xp = std::floor( px( hx ) ) + 0.5f;
                cv.Line( xp, static_cast<float>( top_h + 2 ), xp, static_cast<float>( ih - bot_h - 2 ),
                         col, 1.0f, true, 3.5f, 2.5f );
                if ( base_up.size() >= 3 && base_lo.size() >= 3 )
                {
                    const double piv_y = 0.5 * ( LinInterp( base_up, hx ) + LinInterp( base_lo, hx ) );
                    cv.Circle( px( hx ), py( piv_y ), 2.2f,
                               Gdiplus::Color( 255, 255, 255, 255 ), col, 1.15f );
                }
            };
            if ( le_flap ) draw_hinge( le_hinge_x, Gdiplus::Color( 235, 234, 88, 12 ) );
            if ( te_flap ) draw_hinge( te_hinge_x, Gdiplus::Color( 235, 220, 38, 38 ) );

            // 翼型中弧线、最大厚度卡尺与高对比度光顺轮廓（无内部填充）
            if ( active_sm.size() >= 4 )
            {
                const auto act_pf = to_pointf( active_sm );
                size_t le_idx = 0;
                for ( size_t i = 0; i < act_pf.size(); ++i )
                {
                    if ( active_sm[i].first < active_sm[le_idx].first ) le_idx = i;
                }

                // 中弧线与最大厚度标尺（未开启刚性偏转襟翼时绘制）
                if ( !le_flap && !te_flap )
                {
                    std::vector<std::pair<double, double>> act_up, act_lo;
                    SplitSurfaces( active_sm, act_up, act_lo );
                    if ( act_up.size() >= 4 && act_lo.size() >= 4 )
                    {
                        const int nc = 81;
                        std::vector<Gdiplus::PointF> camber_pf;
                        camber_pf.reserve( nc );
                        double max_abs_c = 0.0, max_t = 0.0, max_tx = 0.30, max_yu = 0.0, max_yl = 0.0;
                        for ( int i = 0; i < nc; ++i )
                        {
                            const double xc = 0.5 * ( 1.0 - std::cos( kPi * i / ( nc - 1 ) ) );
                            const double yu = LinInterp( act_up, xc );
                            const double yl = LinInterp( act_lo, xc );
                            const double yc = 0.5 * ( yu + yl );
                            const double tt = yu - yl;
                            camber_pf.emplace_back( px( xc ), py( yc ) );
                            max_abs_c = std::max( max_abs_c, std::fabs( yc ) );
                            if ( tt > max_t ) { max_t = tt; max_tx = xc; max_yu = yu; max_yl = yl; }
                        }
                        if ( max_abs_c > 0.0025 )
                        {
                            cv.Polyline( camber_pf, Gdiplus::Color( 165, 13, 118, 148 ), 0.95f, false, true );
                        }
                        if ( !show_mod && max_t > 0.015 )
                        {
                            const float tx_px = std::floor( px( max_tx ) ) + 0.5f;
                            const float ty_u = py( max_yu ), ty_l = py( max_yl );
                            const Gdiplus::Color gc( 125, 29, 78, 216 );
                            cv.Line( tx_px, ty_u + 1.0f, tx_px, ty_l - 1.0f, gc, 0.85f );
                            cv.Line( tx_px - 3.0f, ty_u + 1.0f, tx_px + 3.0f, ty_u + 1.0f, gc, 0.85f );
                            cv.Line( tx_px - 3.0f, ty_l - 1.0f, tx_px + 3.0f, ty_l - 1.0f, gc, 0.85f );
                        }
                    }
                }

                // 基准对比虚线（修型模式）
                if ( show_mod && smooth_base.size() >= 4 )
                {
                    const auto base_pf = to_pointf( smooth_base );
                    cv.Polyline( base_pf, Gdiplus::Color( 225, 100, 116, 139 ), 1.15f,
                                 is_closed_te( smooth_base ), true );
                }

                // 主轮廓高对比度亚像素实线（钝后缘自动闭合）
                cv.Polyline( act_pf, Gdiplus::Color( 255, 11, 87, 164 ), 1.55f,
                             is_closed_te( active_sm ), false );

                // 前缘与后缘微锚点
                cv.Circle( act_pf[le_idx].X, act_pf[le_idx].Y, 1.85f,
                           Gdiplus::Color( 255, 255, 255, 255 ),
                           Gdiplus::Color( 255, 11, 87, 164 ), 1.1f );
                const float te_x = 0.5f * ( act_pf.front().X + act_pf.back().X );
                const float te_y = 0.5f * ( act_pf.front().Y + act_pf.back().Y );
                cv.Circle( te_x, te_y, 1.6f,
                           Gdiplus::Color( 255, 255, 255, 255 ),
                           Gdiplus::Color( 255, 11, 87, 164 ), 1.0f );
            }

            cv.gfx->ResetClip();

            // 底部弦长标尺底带
            cv.FillRect( 0.0f, static_cast<float>( ih - bot_h ),
                         static_cast<float>( iw ), static_cast<float>( bot_h ),
                         Gdiplus::Color( 190, 238, 243, 250 ) );
            cv.Line( 0.0f, std::floor( static_cast<float>( ih - bot_h ) ) + 0.5f,
                     static_cast<float>( iw ), std::floor( static_cast<float>( ih - bot_h ) ) + 0.5f,
                     Gdiplus::Color( 255, 203, 213, 225 ), 0.9f );

            // 顶部毛玻璃标题条
            cv.FillRect( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( top_h ),
                         Gdiplus::Color( 232, 226, 235, 246 ) );
            cv.Line( 0.0f, static_cast<float>( top_h ) - 0.5f,
                     static_cast<float>( iw ), static_cast<float>( top_h ) - 0.5f,
                     Gdiplus::Color( 255, 186, 201, 220 ), 1.0f );

            // 修型对比图例线样（紧贴右上角文字）
            if ( show_mod )
            {
                const float ly = 9.0f;
                cv.Line( static_cast<float>( iw - 102 ), ly, static_cast<float>( iw - 86 ), ly,
                         Gdiplus::Color( 235, 100, 116, 139 ), 1.2f, true, 3.5f, 2.2f );
                cv.Line( static_cast<float>( iw - 51 ), ly, static_cast<float>( iw - 35 ), ly,
                         Gdiplus::Color( 255, 11, 87, 164 ), 1.85f, false );
            }

            cv.BlitHiDpiToFltk( ix, iy );
        }
        else
        {
            // GDI+ 异常回退：保持最基本可见性
            fl_color( fl_rgb_color( 0, 103, 192 ) );
            for ( size_t i = 1; i < active_sm.size(); ++i )
            {
                fl_line( ix + static_cast<int>( std::round( px( active_sm[i - 1].first ) ) ),
                         iy + static_cast<int>( std::round( py( active_sm[i - 1].second ) ) ),
                         ix + static_cast<int>( std::round( px( active_sm[i].first ) ) ),
                         iy + static_cast<int>( std::round( py( active_sm[i].second ) ) ) );
            }
        }

        // ClearType UTF-8 顶栏标题、图例与底部弦长刻度
        fl_font( FL_HELVETICA_BOLD, 10 );
        fl_color( fl_rgb_color( 15, 23, 42 ) );
        const std::string header = "等比例预览 (1:1)  " + title_name;
        fl_draw( header.c_str(), ix + 6, iy + 13 );

        if ( show_mod )
        {
            fl_font( FL_HELVETICA, 10 );
            fl_color( fl_rgb_color( 71, 85, 105 ) );
            fl_draw( "基准", ix + iw - 82, iy + 13 );
            fl_color( fl_rgb_color( 11, 87, 164 ) );
            fl_draw( "修型", ix + iw - 31, iy + 13 );
        }
        else if ( base_pts.size() >= 4 )
        {
            const std::string info = "t=" + Fmt( base_thick * 100.0, 1 ) + "%  c=" +
                                     ( base_camber >= 0.0 ? "+" : "" ) + Fmt( base_camber * 100.0, 1 ) + "%  (" +
                                     std::to_string( base_pts.size() ) + "点→平滑)";
            fl_font( FL_HELVETICA, 9 );
            fl_color( fl_rgb_color( 71, 85, 105 ) );
            const int tw = static_cast<int>( fl_width( info.c_str() ) );
            fl_draw( info.c_str(), ix + iw - tw - 6, iy + 12 );
        }

        fl_font( FL_HELVETICA, 9 );
        fl_color( fl_rgb_color( 100, 116, 139 ) );
        const double ticks[5] = { 0.0, 0.25, 0.50, 0.75, 1.00 };
        const char* tlabels[5] = { "0", "0.25", "0.50", "0.75", "1.00c" };
        for ( int k = 0; k < 5; ++k )
        {
            const int lw = static_cast<int>( fl_width( tlabels[k] ) );
            int tx = ix + static_cast<int>( std::round( px( ticks[k] ) ) ) - lw / 2;
            tx = std::max( ix + 2, std::min( ix + iw - lw - 2, tx ) );
            fl_draw( tlabels[k], tx, iy + ih - 3 );
        }

        fl_pop_clip();
    }
};

// ===========================================================================
// 1. AircraftForwardPanel 实现
// ===========================================================================
AircraftForwardPanel::AircraftForwardPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs )
    : Fl_Group( X, Y, W, H ), m_Cbs( std::move( cbs ) )
{
    BuildUI();
    ApplyPreset( "conventional" );
    end();
}

void AircraftForwardPanel::BuildUI()
{
    const int X = x(), Y = y(), W = w(), H = h();
    const int LX = X + 6, LY = Y + 6, LW = 640, LH = H - 12;
    const int RX = X + 654, RY = Y + 6, RW = W - 660;

    m_SubTabs = new Fl_Tabs( LX, LY, LW, LH );
    m_SubTabs->labelsize( 12 );

    // ---- Sub-tab 1: 基本参数与部件 ----
    Fl_Group* g_basic = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "基本参数与部件" );
    g_basic->labelsize( 12 );
    {
        const int c1L = LX + 8, c1W = 98, c1I = LX + 110, c1IW = 198;
        const int c2L = LX + 318, c2W = 104, c2I = LX + 426, c2IW = 200;
        int ry = LY + 34;

        MakeLabel( c1L, ry, c1W, 24, "气动布局:" );
        m_ConfigChoice = new Fl_Choice( c1I, ry, c1IW, 24 );
        m_ConfigChoice->textsize( 12 );
        for ( int i = 0; i < 5; ++i ) m_ConfigChoice->add( kAircraftConfigLabels[i] );
        m_ConfigChoice->value( 0 );
        m_ConfigChoice->callback( ConfigChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "动力类型:" );
        m_EngineChoice = new Fl_Choice( c2I, ry, c2IW, 24 );
        m_EngineChoice->textsize( 12 );
        for ( int i = 0; i < 5; ++i ) m_EngineChoice->add( kAircraftEngineLabels[i] );
        m_EngineChoice->value( 0 );
        m_EngineChoice->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "参与部件:" );
        m_FuseCheck = new Fl_Check_Button( c1I, ry, 96, 24, "机身" );
        m_FuseCheck->value( 1 );
        m_FuseCheck->labelsize( 12 );
        m_FuseCheck->callback( ChangedCB, this );
        m_TwinVTailCheck = new Fl_Check_Button( c1I + 104, ry, 105, 24, "双垂尾" );
        m_TwinVTailCheck->labelsize( 12 );
        m_TwinVTailCheck->callback( ChangedCB, this );
        m_WingletCheck = new Fl_Check_Button( c1I + 216, ry, 115, 24, "翼梢小翼" );
        m_WingletCheck->labelsize( 12 );
        m_WingletCheck->callback( ChangedCB, this );
        m_FWVTailCheck = new Fl_Check_Button( c1I + 338, ry, 145, 24, "飞翼中央垂尾" );
        m_FWVTailCheck->labelsize( 12 );
        m_FWVTailCheck->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "翼展 b (m):" );
        m_SpanInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_SpanInput->when( FL_WHEN_CHANGED );
        m_SpanInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "平均弦长 c (m):" );
        m_ChordInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_ChordInput->when( FL_WHEN_CHANGED );
        m_ChordInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "起飞重量 (kg):" );
        m_MtowInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_MtowInput->when( FL_WHEN_CHANGED );
        m_MtowInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "任务载重 (kg):" );
        m_PayloadInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_PayloadInput->when( FL_WHEN_CHANGED );
        m_PayloadInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "巡航速度(m/s):" );
        m_SpeedInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_SpeedInput->when( FL_WHEN_CHANGED );
        m_SpeedInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "巡航高度 (m):" );
        m_AltInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_AltInput->when( FL_WHEN_CHANGED );
        m_AltInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "失速上限(m/s):" );
        m_StallInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_StallInput->when( FL_WHEN_CHANGED );
        m_StallInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "主翼翼型:" );
        m_AirfoilChoice = new Fl_Choice( c2I, ry, c2IW, 24 );
        m_AirfoilChoice->textsize( 11 );
        for ( int i = 0; i < kAircraftAirfoilCount; ++i ) m_AirfoilChoice->add( kAircraftAirfoils[i].label );
        m_AirfoilChoice->value( 0 );
        m_AirfoilChoice->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "重心方式:" );
        m_CgModeChoice = new Fl_Choice( c1I, ry, c1IW, 24 );
        m_CgModeChoice->textsize( 11 );
        m_CgModeChoice->add( "按静稳定裕度反算重心（推荐）" );
        m_CgModeChoice->add( "已知重心位置校核裕度" );
        m_CgModeChoice->value( 0 );
        m_CgModeChoice->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "裕度／重心%:" );
        m_SmInput = new Fl_Float_Input( c2I, ry, 94, 24 );
        m_SmInput->tooltip( "目标静稳定裕度 (%MAC)" );
        m_SmInput->when( FL_WHEN_CHANGED );
        m_SmInput->callback( ChangedCB, this );
        m_CgInput = new Fl_Float_Input( c2I + 104, ry, 96, 24 );
        m_CgInput->tooltip( "已知重心位置 (%MAC)" );
        m_CgInput->when( FL_WHEN_CHANGED );
        m_CgInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "平尾容积 Vh:" );
        m_VhInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_VhInput->when( FL_WHEN_CHANGED );
        m_VhInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "垂尾容积 Vv:" );
        m_VvInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_VvInput->when( FL_WHEN_CHANGED );
        m_VvInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "方案名称:" );
        m_NameInput = new Fl_Input( c1I, ry, 516, 24 );

        ry += 34;
        Fl_Box* pre_lbl = MakeLabel( c1L, ry, c1W, 24, "快捷预设:" );
        (void)pre_lbl;
        Fl_Button* b1 = new Fl_Button( c1I, ry, 96, 25, "常规固定翼" ); b1->labelsize( 11 ); b1->callback( PresetConvCB, this );
        Fl_Button* b2 = new Fl_Button( c1I + 102, ry, 86, 25, "V 尾布局" ); b2->labelsize( 11 ); b2->callback( PresetVTailCB, this );
        Fl_Button* b3 = new Fl_Button( c1I + 194, ry, 86, 25, "无尾飞翼" ); b3->labelsize( 11 ); b3->callback( PresetFWCB, this );
        Fl_Button* b4 = new Fl_Button( c1I + 286, ry, 86, 25, "鸭翼布局" ); b4->labelsize( 11 ); b4->callback( PresetCanardCB, this );
        Fl_Button* b5 = new Fl_Button( c1I + 378, ry, 92, 25, "串列翼布局" ); b5->labelsize( 11 ); b5->callback( PresetTandemCB, this );

        ry += 32;
        Fl_Box* tip = new Fl_Box( LX + 14, ry, LW - 28, 24,
            "提示：点击下方“开始正向计算”调用 OpenVSP + VSPAERO 输出完整气动/静稳报告；或点右侧按钮秒级预览 3D。" );
        tip->labelsize( 11 );
        tip->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        tip->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    g_basic->end();

    // ---- Sub-tab 2: 外形参数（滑块调形） ----
    Fl_Group* g_shape = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "外形滑块调形" );
    g_shape->labelsize( 12 );
    {
        const int s1 = LX + 8, s2 = LX + 322, lw = 114, sw = 186;
        int ry = LY + 38;
        m_TaperSlider    = MakeSlider( s1, ry, lw, sw, 22, "梢根比 λ:",      0.25, 1.00, 0.02, 0.60, ChangedCB, this );
        m_SweepSlider    = MakeSlider( s2, ry, lw, sw, 22, "后掠角 (°):",   -10.0, 45.0, 0.5,  5.0,  ChangedCB, this );
        ry += 34;
        m_DihedralSlider = MakeSlider( s1, ry, lw, sw, 22, "上反角 (°):",    -6.0, 12.0, 0.5,  3.0,  ChangedCB, this );
        m_TwistSlider    = MakeSlider( s2, ry, lw, sw, 22, "翼尖扭转 (°):",  -8.0,  6.0, 0.5, -2.0,  ChangedCB, this );
        ry += 34;
        m_IncidenceSlider= MakeSlider( s1, ry, lw, sw, 22, "主翼安装角(°):", -4.0,  6.0, 0.5,  0.0,  ChangedCB, this );
        m_TailDihSlider  = MakeSlider( s2, ry, lw, sw, 22, "V尾上反角(°):", -60.0, 60.0, 1.0, 40.0,  ChangedCB, this );
        ry += 34;
        m_FuseLenSlider  = MakeSlider( s1, ry, lw, sw, 22, "机身长度 (m):",   0.4, 12.0, 0.05, 2.8,  ChangedCB, this );
        m_FuseDiaSlider  = MakeSlider( s2, ry, lw, sw, 22, "机身直径 (m):",  0.08,  1.5, 0.02, 0.30, ChangedCB, this );
        ry += 34;
        m_WingletScaleSlider = MakeSlider( s1, ry, lw, sw, 22, "翼梢小翼比例:", 0.4, 2.0, 0.05, 1.0, ChangedCB, this );
        m_CanardScaleSlider  = MakeSlider( s2, ry, lw, sw, 22, "鸭翼面积比例:", 0.5, 1.6, 0.05, 1.0, ChangedCB, this );
        ry += 34;
        m_CanardIncSlider    = MakeSlider( s1, ry, lw, sw, 22, "鸭翼安装角(°):",-1.0, 7.0, 0.2, 3.5, ChangedCB, this );
        m_TandemScaleSlider  = MakeSlider( s2, ry, lw, sw, 22, "串列后翼比例:", 0.6, 1.4, 0.05, 1.0, ChangedCB, this );
        ry += 34;
        m_TandemDecSlider    = MakeSlider( s1, ry, lw, sw, 22, "串列安装角差:", 0.0, 5.0, 0.2, 1.5, ChangedCB, this );
        Fl_Button* reset_btn = new Fl_Button( s2 + 120, ry, 180, 24, "恢复外形滑块默认" );
        reset_btn->labelsize( 12 );
        reset_btn->callback( ResetShapeCB, this );
    }
    g_shape->end();

    // ---- Sub-tab 3: VSPAERO 求解参数 ----
    Fl_Group* g_solver = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "VSPAERO 求解参数" );
    g_solver->labelsize( 12 );
    {
        const int c1L = LX + 12, c1W = 128, c1I = LX + 144, c1IW = 150;
        const int c2L = LX + 320, c2W = 128, c2I = LX + 452, c2IW = 150;
        int ry = LY + 46;
        MakeLabel( c1L, ry, c1W, 24, "迎角起点 αmin (°):" );
        m_AoaStartInput = new Fl_Float_Input( c1I, ry, c1IW, 24 ); m_AoaStartInput->value( "-4.0" );
        MakeLabel( c2L, ry, c2W, 24, "迎角终点 αmax (°):" );
        m_AoaEndInput = new Fl_Float_Input( c2I, ry, c2IW, 24 ); m_AoaEndInput->value( "10.0" );

        ry += 36;
        MakeLabel( c1L, ry, c1W, 24, "迎角扫描点数:" );
        m_AoaNptsInput = new Fl_Int_Input( c1I, ry, c1IW, 24 ); m_AoaNptsInput->value( "8" );
        MakeLabel( c2L, ry, c2W, 24, "尾迹迭代 WakeIters:" );
        m_WakeItersInput = new Fl_Int_Input( c2I, ry, c2IW, 24 ); m_WakeItersInput->value( "3" );

        ry += 36;
        MakeLabel( c1L, ry, c1W, 24, "OpenMP CPU 线程:" );
        m_CpuInput = new Fl_Int_Input( c1I, ry, c1IW, 24 ); m_CpuInput->value( "4" );

        ry += 42;
        m_StabilityCheck = new Fl_Check_Button( LX + 36, ry, 280, 24, "计算静稳定性与控制导数 (.stab)" );
        m_StabilityCheck->value( 1 );
        m_StabilityCheck->labelsize( 12 );

        ry += 30;
        m_StabRefineCheck = new Fl_Check_Button( LX + 36, ry, 460, 24,
            "自动执行静稳定微调（取消勾选则严格保持正向输入几何不变）" );
        m_StabRefineCheck->value( 0 );
        m_StabRefineCheck->labelsize( 12 );
    }
    g_solver->end();

    m_SubTabs->end();

    // ---- 右侧实时 2D 预览与实时校核 ----
    Fl_Box* pv_title = new Fl_Box( RX, RY, RW, 18, "实时 2D 平面布局预览（原生内嵌）" );
    pv_title->labelfont( FL_HELVETICA_BOLD );
    pv_title->labelsize( 12 );
    pv_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    m_Preview = new AircraftPreviewWidget( RX, RY + 20, RW, 184 );

    Fl_Box* chk_title = new Fl_Box( RX, RY + 208, RW, 18, "实时气动与静稳定校核（ISA 本地估算）" );
    chk_title->labelfont( FL_HELVETICA_BOLD );
    chk_title->labelsize( 12 );
    chk_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    m_Readout = new Fl_Multiline_Output( RX, RY + 228, RW, 134 );
    m_Readout->textfont( FL_COURIER );
    m_Readout->textsize( 11 );
    m_Readout->color( fl_rgb_color( 248, 250, 252 ) );

    m_QuickModelBtn = new Fl_Button( RX, RY + 368, 224, 30, "快速建模并预览 3D (~1s)" );
    m_QuickModelBtn->labelsize( 12 );
    m_QuickModelBtn->labelfont( FL_HELVETICA_BOLD );
    m_QuickModelBtn->color( fl_rgb_color( 219, 234, 254 ) );
    m_QuickModelBtn->callback( QuickModelCB, this );
    m_QuickModelBtn->tooltip( "直接调用 OpenVSP 按当前正向参数生成三维模型并自动载入主视图（不运行 VSPAERO）" );

    m_SyncPromptBtn = new Fl_Button( RX + 232, RY + 368, RW - 232, 30, "同步到自然语言" );
    m_SyncPromptBtn->labelsize( 11 );
    m_SyncPromptBtn->callback( SyncPromptCB, this );
    m_SyncPromptBtn->tooltip( "将当前正向参数转化为自然语言需求并填入 AI 设计页" );
}

void AircraftForwardPanel::ApplyPreset( const std::string& config_id )
{
    int idx = 0;
    for ( int i = 0; i < 5; ++i )
    {
        if ( config_id == kAircraftConfigs[i] ) { idx = i; break; }
    }
    m_ConfigChoice->value( idx );
    m_LastConfigIdx = idx;
    m_EngineChoice->value( 0 );
    if ( config_id == "flying_wing" )
    {
        m_FuseCheck->value( 0 );
        m_TwinVTailCheck->value( 0 );
        m_WingletCheck->value( 1 );
        m_FWVTailCheck->value( 0 );
        m_SpanInput->value( "3.4" );
        m_ChordInput->value( "0.60" );
        m_MtowInput->value( "18.0" );
        m_PayloadInput->value( "4.0" );
        m_SpeedInput->value( "28.0" );
        m_AltInput->value( "1000" );
        m_StallInput->value( "14.0" );
        m_AirfoilChoice->value( 5 ); // MH45
        m_SmInput->value( "10.0" );
        m_CgInput->value( "22.0" );
        m_VhInput->value( "0.50" );
        m_VvInput->value( "0.035" );
        m_NameInput->value( "飞翼布局正向设计方案" );
        m_TaperSlider->value( 0.52 );
        m_SweepSlider->value( 24.0 );
        m_DihedralSlider->value( 2.0 );
        m_TwistSlider->value( -4.0 );
        m_FuseLenSlider->value( 0.95 );
        m_FuseDiaSlider->value( 0.24 );
    }
    else if ( config_id == "vtail" )
    {
        m_FuseCheck->value( 1 );
        m_TwinVTailCheck->value( 0 );
        m_WingletCheck->value( 0 );
        m_FWVTailCheck->value( 0 );
        m_SpanInput->value( "4.6" );
        m_ChordInput->value( "0.52" );
        m_MtowInput->value( "25.0" );
        m_PayloadInput->value( "6.0" );
        m_SpeedInput->value( "28.0" );
        m_AltInput->value( "1500" );
        m_StallInput->value( "13.8" );
        m_AirfoilChoice->value( 1 ); // NACA2412
        m_SmInput->value( "11.0" );
        m_CgInput->value( "25.0" );
        m_VhInput->value( "0.55" );
        m_VvInput->value( "0.040" );
        m_NameInput->value( "V 尾布局正向设计方案" );
        m_TaperSlider->value( 0.58 );
        m_SweepSlider->value( 4.0 );
        m_DihedralSlider->value( 3.0 );
        m_TwistSlider->value( -1.5 );
        m_TailDihSlider->value( 38.0 );
        m_FuseLenSlider->value( 3.2 );
        m_FuseDiaSlider->value( 0.30 );
    }
    else if ( config_id == "canard" )
    {
        m_FuseCheck->value( 1 );
        m_TwinVTailCheck->value( 0 );
        m_WingletCheck->value( 0 );
        m_FWVTailCheck->value( 0 );
        m_SpanInput->value( "4.0" );
        m_ChordInput->value( "0.50" );
        m_MtowInput->value( "25.0" );
        m_PayloadInput->value( "5.0" );
        m_SpeedInput->value( "28.0" );
        m_AltInput->value( "1000" );
        m_StallInput->value( "13.5" );
        m_AirfoilChoice->value( 2 ); // NACA4412
        m_SmInput->value( "10.0" );
        m_CgInput->value( "24.0" );
        m_VhInput->value( "0.50" );
        m_VvInput->value( "0.040" );
        m_NameInput->value( "鸭翼布局正向设计方案" );
        m_TaperSlider->value( 0.60 );
        m_SweepSlider->value( 8.0 );
        m_DihedralSlider->value( 2.5 );
        m_TwistSlider->value( -1.0 );
        m_CanardScaleSlider->value( 1.0 );
        m_CanardIncSlider->value( 3.5 );
        m_FuseLenSlider->value( 3.0 );
        m_FuseDiaSlider->value( 0.30 );
    }
    else if ( config_id == "tandem" )
    {
        m_FuseCheck->value( 1 );
        m_TwinVTailCheck->value( 0 );
        m_WingletCheck->value( 0 );
        m_FWVTailCheck->value( 0 );
        m_SpanInput->value( "3.6" );
        m_ChordInput->value( "0.42" );
        m_MtowInput->value( "30.0" );
        m_PayloadInput->value( "6.0" );
        m_SpeedInput->value( "26.0" );
        m_AltInput->value( "1000" );
        m_StallInput->value( "13.0" );
        m_AirfoilChoice->value( 2 ); // NACA4412
        m_SmInput->value( "10.0" );
        m_CgInput->value( "26.0" );
        m_VhInput->value( "0.50" );
        m_VvInput->value( "0.040" );
        m_NameInput->value( "串列翼布局正向设计方案" );
        m_TaperSlider->value( 0.60 );
        m_SweepSlider->value( 4.0 );
        m_DihedralSlider->value( 2.0 );
        m_TwistSlider->value( 0.0 );
        m_TandemScaleSlider->value( 1.0 );
        m_TandemDecSlider->value( 1.8 );
        m_FuseLenSlider->value( 2.9 );
        m_FuseDiaSlider->value( 0.30 );
    }
    else // conventional
    {
        m_FuseCheck->value( 1 );
        m_TwinVTailCheck->value( 0 );
        m_WingletCheck->value( 0 );
        m_FWVTailCheck->value( 0 );
        m_SpanInput->value( "4.5" );
        m_ChordInput->value( "0.55" );
        m_MtowInput->value( "25.0" );
        m_PayloadInput->value( "5.0" );
        m_SpeedInput->value( "25.0" );
        m_AltInput->value( "1000" );
        m_StallInput->value( "13.0" );
        m_AirfoilChoice->value( 0 ); // auto
        m_SmInput->value( "10.0" );
        m_CgInput->value( "25.0" );
        m_VhInput->value( "0.55" );
        m_VvInput->value( "0.040" );
        m_NameInput->value( "常规固定翼正向设计方案" );
        m_TaperSlider->value( 0.60 );
        m_SweepSlider->value( 3.0 );
        m_DihedralSlider->value( 3.0 );
        m_TwistSlider->value( -1.5 );
        m_IncidenceSlider->value( 0.0 );
        m_TailDihSlider->value( 40.0 );
        m_FuseLenSlider->value( 2.8 );
        m_FuseDiaSlider->value( 0.28 );
        m_WingletScaleSlider->value( 1.0 );
    }
    UpdateControlStates();
    RefreshLiveCheck();
}

void AircraftForwardPanel::ResetShapeSliders()
{
    const std::string cfg = kAircraftConfigs[std::max( 0, std::min( 4, m_ConfigChoice ? m_ConfigChoice->value() : 0 ) )];
    if ( cfg == "flying_wing" )
    {
        const double c = std::max( 0.05, ReadDouble( m_ChordInput, 0.58 ) );
        const double cr = 2.0 * c / ( 1.0 + 0.52 );
        const double fw_len = std::round( ClampD( cr * 1.22, 0.45, 2.2 ) * 20.0 ) / 20.0;
        m_TaperSlider->value( 0.52 );
        m_SweepSlider->value( 24.0 );
        m_DihedralSlider->value( 2.0 );
        m_TwistSlider->value( -4.0 );
        m_IncidenceSlider->value( 0.0 );
        m_TailDihSlider->value( 40.0 );
        m_FuseLenSlider->value( fw_len );
        m_FuseDiaSlider->value( 0.24 );
        m_WingletScaleSlider->value( 1.0 );
        m_CanardScaleSlider->value( 1.0 );
        m_CanardIncSlider->value( 3.5 );
        m_TandemScaleSlider->value( 1.0 );
        m_TandemDecSlider->value( 1.5 );
        RefreshLiveCheck();
        return;
    }
    m_TaperSlider->value( 0.60 );
    m_SweepSlider->value( 3.0 );
    m_DihedralSlider->value( 3.0 );
    m_TwistSlider->value( -1.5 );
    m_IncidenceSlider->value( 0.0 );
    m_TailDihSlider->value( 40.0 );
    m_FuseLenSlider->value( 2.8 );
    m_FuseDiaSlider->value( 0.28 );
    m_WingletScaleSlider->value( 1.0 );
    m_CanardScaleSlider->value( 1.0 );
    m_CanardIncSlider->value( 3.5 );
    m_TandemScaleSlider->value( 1.0 );
    m_TandemDecSlider->value( 1.5 );
    RefreshLiveCheck();
}

void AircraftForwardPanel::OnConfigChanged()
{
    const int idx = std::max( 0, std::min( 4, m_ConfigChoice ? m_ConfigChoice->value() : 0 ) );
    if ( idx == m_LastConfigIdx )
    {
        RefreshLiveCheck();
        return;
    }
    const std::string prev_cfg = kAircraftConfigs[std::max( 0, std::min( 4, m_LastConfigIdx ) )];
    const std::string next_cfg = kAircraftConfigs[idx];
    m_LastConfigIdx = idx;

    const double b = std::max( 0.3, ReadDouble( m_SpanInput, 4.0 ) );
    const double c = std::max( 0.05, ReadDouble( m_ChordInput, 0.55 ) );
    const double tr = m_TaperSlider ? ClampD( m_TaperSlider->value(), 0.22, 1.0 ) : 0.60;
    const double cr = 2.0 * c / ( 1.0 + tr );

    if ( next_cfg == "flying_wing" )
    {
        // 切换至飞翼布局：默认关闭长筒机身并同步紧凑中央体尺寸，避免沿用常规布局 2.8m 长机身
        if ( m_FuseCheck ) m_FuseCheck->value( 0 );
        if ( m_WingletCheck ) m_WingletCheck->value( 1 );
        if ( m_FuseLenSlider )
        {
            const double fw_len = std::round( ClampD( cr * 1.22, 0.45, 2.2 ) * 20.0 ) / 20.0;
            m_FuseLenSlider->value( fw_len );
        }
        if ( m_FuseDiaSlider && m_FuseDiaSlider->value() > 0.35 * cr + 0.12 )
        {
            const double fw_dia = std::round( ClampD( std::min( 0.26, 0.32 * cr ), 0.10, 0.45 ) * 50.0 ) / 50.0;
            m_FuseDiaSlider->value( fw_dia );
        }
        if ( m_SweepSlider && m_SweepSlider->value() < 12.0 ) m_SweepSlider->value( 24.0 );
        if ( m_TwistSlider && m_TwistSlider->value() > -2.5 ) m_TwistSlider->value( -4.0 );
    }
    else if ( prev_cfg == "flying_wing" )
    {
        // 从飞翼切回常规/V尾/鸭翼/串列翼：恢复常规机身开关、长度比例与后掠/扭转默认值
        if ( m_FuseCheck ) m_FuseCheck->value( 1 );
        if ( m_FuseLenSlider && m_FuseLenSlider->value() < std::max( 1.6 * cr, 0.42 * b ) )
        {
            const double std_len = std::round( ClampD( 0.68 * b, 1.4, 10.0 ) * 10.0 ) / 10.0;
            m_FuseLenSlider->value( std_len );
        }
        if ( m_SweepSlider && m_SweepSlider->value() >= 20.0 )
        {
            m_SweepSlider->value( next_cfg == "canard" ? 8.0 : 4.0 );
        }
        if ( m_TwistSlider && m_TwistSlider->value() <= -3.5 )
        {
            m_TwistSlider->value( next_cfg == "tandem" ? 0.0 : -1.5 );
        }
    }
    RefreshLiveCheck();
}

void AircraftForwardPanel::UpdateControlStates()
{
    const bool by_sm = ( m_CgModeChoice->value() == 0 );
    if ( by_sm ) { m_SmInput->activate(); m_CgInput->deactivate(); }
    else         { m_SmInput->deactivate(); m_CgInput->activate(); }

    const std::string cfg = kAircraftConfigs[std::max( 0, std::min( 4, m_ConfigChoice->value() ) )];
    if ( cfg == "flying_wing" ) m_FWVTailCheck->activate();
    else { m_FWVTailCheck->value( 0 ); m_FWVTailCheck->deactivate(); }
    if ( cfg == "conventional" ) m_TwinVTailCheck->activate();
    else { m_TwinVTailCheck->value( 0 ); m_TwinVTailCheck->deactivate(); }
}

void AircraftForwardPanel::RefreshLiveCheck()
{
    UpdateControlStates();
    const std::string cfg = kAircraftConfigs[std::max( 0, std::min( 4, m_ConfigChoice->value() ) )];
    const double b = std::max( 0.3, ReadDouble( m_SpanInput, 4.0 ) );
    const double c = std::max( 0.05, ReadDouble( m_ChordInput, 0.45 ) );
    const double mtow = std::max( 0.5, ReadDouble( m_MtowInput, 25.0 ) );
    const double vc = std::max( 5.0, ReadDouble( m_SpeedInput, 25.0 ) );
    const double alt = ReadDouble( m_AltInput, 1000.0 );
    const double vs_lim = std::max( 3.0, ReadDouble( m_StallInput, 12.0 ) );
    const double vh = std::max( 0.0, ReadDouble( m_VhInput, 0.55 ) );
    const double vv = std::max( 0.0, ReadDouble( m_VvInput, 0.04 ) );
    const int af_i = std::max( 0, std::min( kAircraftAirfoilCount - 1, m_AirfoilChoice->value() ) );
    const double clmax = kAircraftAirfoils[af_i].clmax * 0.90;

    const IsaAtm atm = ComputeIsa( alt );
    double S = b * c;
    const double ar = b / c;
    double S_eff = S;
    if ( cfg == "tandem" ) S_eff = S * ( 1.0 + 0.85 * m_TandemScaleSlider->value() );
    else if ( cfg == "canard" ) S_eff = S * ( 1.0 + 0.14 * m_CanardScaleSlider->value() );

    const double W = mtow * kGravity;
    const double q = 0.5 * atm.rho * vc * vc;
    const double cl_cruise = W / std::max( q * S_eff, 1e-6 );
    const double v_stall = std::sqrt( 2.0 * W / std::max( atm.rho * S_eff * clmax, 1e-6 ) );
    const double e_osw = 0.80;
    const double cd0 = 0.024 + ( m_FuseCheck->value() ? 0.004 : 0.0 );
    const double cd = cd0 + ( cl_cruise * cl_cruise ) / ( kPi * std::max( ar, 2.0 ) * e_osw );
    const double ld_est = cl_cruise / std::max( cd, 1e-5 );

    const double np_pct = ( cfg == "flying_wing" ) ? 28.0 : ( 25.0 + 18.0 * vh );
    double sm_pct = ReadDouble( m_SmInput, 10.0 );
    double cg_pct = ReadDouble( m_CgInput, 25.0 );
    if ( m_CgModeChoice->value() == 0 ) cg_pct = np_pct - sm_pct;
    else sm_pct = np_pct - cg_pct;

    std::ostringstream out;
    out << "主翼面积 S : " << Fmt( S, 3 ) << " m^2   展弦比 AR : " << Fmt( ar, 2 ) << "\n";
    out << "翼载 W/S   : " << Fmt( mtow / S_eff, 2 ) << " kg/m^2  巡航 CL : " << Fmt( cl_cruise, 3 ) << "\n";
    out << "估算失速Vs : " << Fmt( v_stall, 2 ) << " m/s   估算 L/D  : " << Fmt( ld_est, 1 ) << "\n";
    out << "ISA 密度 ρ : " << Fmt( atm.rho, 4 ) << " kg/m^3 声速 a   : " << Fmt( atm.a, 1 ) << " m/s\n";
    out << "中性点 NP  : " << Fmt( np_pct, 1 ) << "%MAC  设计重心 : " << Fmt( cg_pct, 1 ) << "%MAC\n";
    out << "静稳定裕度 : " << Fmt( sm_pct, 1 ) << "%MAC  ";
    if ( sm_pct < 3.0 ) out << "[告警: 裕度偏低!]";
    else if ( sm_pct > 25.0 ) out << "[提示: 静稳定偏强]";
    else out << "[正常]";
    if ( v_stall > vs_lim * 1.02 ) out << "\n[告警] 估算失速 " << Fmt( v_stall, 1 ) << " > 上限 " << Fmt( vs_lim, 1 ) << " m/s";

    m_Readout->value( out.str().c_str() );

    const int eng_i = std::max( 0, std::min( 4, m_EngineChoice ? m_EngineChoice->value() : 0 ) );
    m_Preview->config = cfg;
    m_Preview->engine = kAircraftEngines[eng_i];
    m_Preview->fuselage_enabled = ( m_FuseCheck->value() != 0 );
    m_Preview->twin_vtail = ( m_TwinVTailCheck->value() != 0 );
    m_Preview->winglet_enabled = ( m_WingletCheck->value() != 0 );
    m_Preview->fw_vtail_enabled = ( m_FWVTailCheck->value() != 0 );
    m_Preview->span_m = b;
    m_Preview->chord_m = c;
    m_Preview->taper = m_TaperSlider->value();
    m_Preview->sweep_deg = m_SweepSlider->value();
    m_Preview->dihedral_deg = m_DihedralSlider->value();
    m_Preview->tail_dihedral_deg = m_TailDihSlider->value();
    m_Preview->winglet_scale = m_WingletScaleSlider->value();
    m_Preview->fuse_len_m = m_FuseLenSlider->value();
    m_Preview->fuse_dia_m = m_FuseDiaSlider->value();
    m_Preview->vh = vh;
    m_Preview->vv = vv;
    m_Preview->canard_scale = m_CanardScaleSlider->value();
    m_Preview->tandem_scale = m_TandemScaleSlider->value();
    m_Preview->cg_pct_mac = cg_pct;
    m_Preview->np_pct_mac = np_pct;
    m_Preview->redraw();
}

AircraftSnapParams AircraftForwardPanel::GetSnapshot() const
{
    AircraftSnapParams s;
    const int cfg_i = std::max( 0, std::min( 4, m_ConfigChoice ? m_ConfigChoice->value() : 0 ) );
    const int eng_i = std::max( 0, std::min( 4, m_EngineChoice ? m_EngineChoice->value() : 0 ) );
    s.config = kAircraftConfigs[cfg_i];
    s.engine = kAircraftEngines[eng_i];
    s.span_m = std::max( 0.3, ReadDouble( m_SpanInput, 4.5 ) );
    s.chord_m = std::max( 0.05, ReadDouble( m_ChordInput, 0.55 ) );
    s.mtow_kg = std::max( 0.5, ReadDouble( m_MtowInput, 25.0 ) );
    s.speed_ms = std::max( 5.0, ReadDouble( m_SpeedInput, 25.0 ) );
    s.alt_m = ReadDouble( m_AltInput, 1000.0 );
    s.dihedral_deg = m_DihedralSlider ? m_DihedralSlider->value() : 3.0;
    s.tail_dihedral_deg = m_TailDihSlider ? m_TailDihSlider->value() : 38.0;
    s.sweep_deg = m_SweepSlider ? m_SweepSlider->value() : 3.0;
    s.taper = m_TaperSlider ? m_TaperSlider->value() : 0.60;
    s.fuse_len_m = m_FuseLenSlider ? m_FuseLenSlider->value() : 2.8;
    s.fuse_dia_m = m_FuseDiaSlider ? m_FuseDiaSlider->value() : 0.28;
    s.vh = std::max( 0.0, ReadDouble( m_VhInput, 0.55 ) );
    s.vv = std::max( 0.0, ReadDouble( m_VvInput, 0.04 ) );
    const double np_pct = ( s.config == "flying_wing" ) ? 28.0 : ( 25.0 + 18.0 * s.vh );
    s.np_pct = np_pct;
    if ( m_CgModeChoice && m_CgModeChoice->value() == 1 )
    {
        s.cg_pct = ReadDouble( m_CgInput, 25.0 );
        s.sm_pct = np_pct - s.cg_pct;
    }
    else
    {
        s.sm_pct = ReadDouble( m_SmInput, 10.0 );
        s.cg_pct = np_pct - s.sm_pct;
    }
    s.winglet_scale = m_WingletScaleSlider ? m_WingletScaleSlider->value() : 1.0;
    s.canard_scale = m_CanardScaleSlider ? m_CanardScaleSlider->value() : 1.0;
    s.tandem_scale = m_TandemScaleSlider ? m_TandemScaleSlider->value() : 1.0;
    s.fuselage_enabled = m_FuseCheck && ( m_FuseCheck->value() != 0 );
    s.twin_vtail = m_TwinVTailCheck && ( m_TwinVTailCheck->value() != 0 );
    s.winglet_enabled = m_WingletCheck && ( m_WingletCheck->value() != 0 );
    s.fw_vtail_enabled = m_FWVTailCheck && ( m_FWVTailCheck->value() != 0 );
    return s;
}

std::string AircraftForwardPanel::BuildForwardParamsJson( bool quick_model_only ) const
{
    const int cfg_i = std::max( 0, std::min( 4, m_ConfigChoice->value() ) );
    const int eng_i = std::max( 0, std::min( 4, m_EngineChoice->value() ) );
    const int af_i  = std::max( 0, std::min( kAircraftAirfoilCount - 1, m_AirfoilChoice->value() ) );
    const std::string name = m_NameInput && m_NameInput->value() ? TrimStr( m_NameInput->value() ) : "";

    std::ostringstream ss;
    ss << std::fixed << std::setprecision( 4 );
    ss << "{\n";
    ss << "    \"name\": \"" << JsonEsc( name ) << "\",\n";
    ss << "    \"configuration\": \"" << kAircraftConfigs[cfg_i] << "\",\n";
    ss << "    \"engine\": \"" << kAircraftEngines[eng_i] << "\",\n";
    ss << "    \"span_m\": " << ClampD( ReadDouble( m_SpanInput, 4.0 ), 0.3, 100.0 ) << ",\n";
    ss << "    \"chord_m\": " << ClampD( ReadDouble( m_ChordInput, 0.45 ), 0.05, 20.0 ) << ",\n";
    ss << "    \"mtow_kg\": " << ClampD( ReadDouble( m_MtowInput, 25.0 ), 0.5, 500000.0 ) << ",\n";
    ss << "    \"payload_kg\": " << ClampD( ReadDouble( m_PayloadInput, 5.0 ), 0.0, 200000.0 ) << ",\n";
    ss << "    \"cruise_speed_ms\": " << ClampD( ReadDouble( m_SpeedInput, 25.0 ), 5.0, 400.0 ) << ",\n";
    ss << "    \"altitude_m\": " << ClampD( ReadDouble( m_AltInput, 1000.0 ), -500.0, 20000.0 ) << ",\n";
    ss << "    \"stall_speed_max_ms\": " << ClampD( ReadDouble( m_StallInput, 12.0 ), 3.0, 150.0 ) << ",\n";
    ss << "    \"airfoil\": \"" << kAircraftAirfoils[af_i].key << "\",\n";
    ss << "    \"cg_mode\": \"" << ( m_CgModeChoice->value() == 0 ? "static_margin" : "cg" ) << "\",\n";
    ss << "    \"static_margin_percent\": " << ReadDouble( m_SmInput, 10.0 ) << ",\n";
    ss << "    \"cg_percent_mac\": " << ReadDouble( m_CgInput, 25.0 ) << ",\n";
    ss << "    \"tail_volume_h\": " << ClampD( ReadDouble( m_VhInput, 0.55 ), 0.0, 3.0 ) << ",\n";
    ss << "    \"tail_volume_v\": " << ClampD( ReadDouble( m_VvInput, 0.04 ), 0.0, 0.5 ) << ",\n";
    ss << "    \"fuselage_enabled\": " << ( m_FuseCheck->value() ? "true" : "false" ) << ",\n";
    ss << "    \"twin_vtail\": " << ( m_TwinVTailCheck->value() ? "true" : "false" ) << ",\n";
    ss << "    \"winglet_enabled\": " << ( m_WingletCheck->value() ? "true" : "false" ) << ",\n";
    ss << "    \"flying_wing_vertical_tail\": " << ( m_FWVTailCheck->value() ? "true" : "false" ) << ",\n";
    ss << "    \"taper_ratio\": " << m_TaperSlider->value() << ",\n";
    ss << "    \"sweep_deg\": " << m_SweepSlider->value() << ",\n";
    ss << "    \"dihedral_deg\": " << m_DihedralSlider->value() << ",\n";
    ss << "    \"twist_deg\": " << m_TwistSlider->value() << ",\n";
    ss << "    \"wing_incidence_deg\": " << m_IncidenceSlider->value() << ",\n";
    ss << "    \"tail_dihedral_deg\": " << m_TailDihSlider->value() << ",\n";
    ss << "    \"fuselage_length_m\": " << m_FuseLenSlider->value() << ",\n";
    ss << "    \"fuselage_diameter_m\": " << m_FuseDiaSlider->value() << ",\n";
    ss << "    \"winglet_scale\": " << m_WingletScaleSlider->value() << ",\n";
    ss << "    \"canard_area_scale\": " << m_CanardScaleSlider->value() << ",\n";
    ss << "    \"canard_incidence_deg\": " << m_CanardIncSlider->value() << ",\n";
    ss << "    \"tandem_rear_scale\": " << m_TandemScaleSlider->value() << ",\n";
    ss << "    \"tandem_decalage_deg\": " << m_TandemDecSlider->value() << ",\n";
    ss << "    \"aoa_start\": " << ReadDouble( m_AoaStartInput, -4.0 ) << ",\n";
    ss << "    \"aoa_end\": " << ReadDouble( m_AoaEndInput, 10.0 ) << ",\n";
    ss << "    \"aoa_npts\": " << std::max( 2, std::min( 61, ReadInt( m_AoaNptsInput, 8 ) ) ) << ",\n";
    ss << "    \"wake_iters\": " << std::max( 1, std::min( 20, ReadInt( m_WakeItersInput, 3 ) ) ) << ",\n";
    ss << "    \"n_cpu\": " << std::max( 1, std::min( 64, ReadInt( m_CpuInput, 4 ) ) ) << ",\n";
    ss << "    \"stability\": " << ( m_StabilityCheck->value() ? "true" : "false" ) << ",\n";
    ss << "    \"stability_refine\": " << ( m_StabRefineCheck->value() ? "true" : "false" ) << ",\n";
    ss << "    \"quick_model_only\": " << ( quick_model_only ? "true" : "false" ) << "\n";
    ss << "  }";
    return ss.str();
}

std::string AircraftForwardPanel::BuildNaturalLanguageSummary() const
{
    const int cfg_i = std::max( 0, std::min( 4, m_ConfigChoice->value() ) );
    const int eng_i = std::max( 0, std::min( 4, m_EngineChoice->value() ) );
    const int af_i  = std::max( 0, std::min( kAircraftAirfoilCount - 1, m_AirfoilChoice->value() ) );
    const double b = ReadDouble( m_SpanInput, 4.0 );
    const double c = ReadDouble( m_ChordInput, 0.45 );
    std::ostringstream ss;
    ss << "设计一架" << kAircraftConfigLabels[cfg_i] << "，" << kAircraftEngineLabels[eng_i]
       << "，最大起飞重量 " << Fmt( ReadDouble( m_MtowInput, 25.0 ), 1 ) << " kg，"
       << "有效载荷 " << Fmt( ReadDouble( m_PayloadInput, 5.0 ), 1 ) << " kg，"
       << "海拔 " << Fmt( ReadDouble( m_AltInput, 1000.0 ), 0 ) << " m，"
       << "巡航速度 " << Fmt( ReadDouble( m_SpeedInput, 25.0 ), 1 ) << " m/s，"
       << "失速速度不超过 " << Fmt( ReadDouble( m_StallInput, 12.0 ), 1 ) << " m/s；"
       << "翼展 " << Fmt( b, 2 ) << " m，平均弦长 " << Fmt( c, 2 ) << " m（翼面积 " << Fmt( b * c, 2 )
       << " m²，展弦比 " << Fmt( b / std::max( c, 0.05 ), 2 ) << "），梢根比 " << Fmt( m_TaperSlider->value(), 2 )
       << "，后掠角 " << Fmt( m_SweepSlider->value(), 1 ) << "°，上反角 " << Fmt( m_DihedralSlider->value(), 1 ) << "°";
    if ( m_CgModeChoice && m_CgModeChoice->value() == 1 )
    {
        ss << "，重心位置 " << Fmt( ReadDouble( m_CgInput, 25.0 ), 1 ) << "%MAC";
    }
    else
    {
        ss << "，静稳定裕度 " << Fmt( ReadDouble( m_SmInput, 10.0 ), 1 ) << "%MAC";
    }
    if ( af_i > 0 ) ss << "，主翼采用 " << kAircraftAirfoils[af_i].key << " 翼型";
    if ( m_WingletCheck->value() ) ss << "，配备翼梢小翼";
    if ( m_TwinVTailCheck->value() ) ss << "，采用双垂尾";
    ss << "。请生成 OpenVSP 模型，完成 VSPAERO 气动与静稳定性计算并生成设计报告。";
    return ss.str();
}

void AircraftForwardPanel::ChangedCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->RefreshLiveCheck(); }
void AircraftForwardPanel::ConfigChangedCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->OnConfigChanged(); }
void AircraftForwardPanel::PresetConvCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->ApplyPreset( "conventional" ); }
void AircraftForwardPanel::PresetVTailCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->ApplyPreset( "vtail" ); }
void AircraftForwardPanel::PresetFWCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->ApplyPreset( "flying_wing" ); }
void AircraftForwardPanel::PresetCanardCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->ApplyPreset( "canard" ); }
void AircraftForwardPanel::PresetTandemCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->ApplyPreset( "tandem" ); }
void AircraftForwardPanel::ResetShapeCB( Fl_Widget*, void* d ) { static_cast<AircraftForwardPanel*>( d )->ResetShapeSliders(); }
void AircraftForwardPanel::QuickModelCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftForwardPanel*>( d );
    if ( p && p->m_Cbs.on_quick_model ) p->m_Cbs.on_quick_model();
}
void AircraftForwardPanel::SyncPromptCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftForwardPanel*>( d );
    if ( p && p->m_Cbs.on_sync_prompt ) p->m_Cbs.on_sync_prompt( p->BuildNaturalLanguageSummary() );
}

// ===========================================================================
// 2. PropellerForwardPanel 实现
// ===========================================================================
PropellerForwardPanel::PropellerForwardPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs )
    : Fl_Group( X, Y, W, H ), m_Cbs( std::move( cbs ) )
{
    BuildUI();
    ApplyPreset( 0 );
    end();
}

PropellerForwardPanel::~PropellerForwardPanel()
{
    StopSpin();
}

void PropellerForwardPanel::BuildUI()
{
    const int X = x(), Y = y(), W = w(), H = h();
    const int LX = X + 6, LY = Y + 6, LW = 640, LH = H - 12;
    const int RX = X + 654, RY = Y + 6, RW = W - 660;

    m_SubTabs = new Fl_Tabs( LX, LY, LW, LH );
    m_SubTabs->labelsize( 12 );

    // ---- Sub-tab 1: 基本参数 ----
    Fl_Group* g_basic = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "基本参数" );
    g_basic->labelsize( 12 );
    {
        const int c1L = LX + 8, c1W = 98, c1I = LX + 110, c1IW = 198;
        const int c2L = LX + 318, c2W = 104, c2I = LX + 426, c2IW = 200;
        int ry = LY + 34;

        MakeLabel( c1L, ry, c1W, 24, "桨型:" );
        m_PropTypeChoice = new Fl_Choice( c1I, ry, c1IW, 24 );
        m_PropTypeChoice->textsize( 12 );
        m_PropTypeChoice->add( "电动螺旋桨" );
        m_PropTypeChoice->add( "油动螺旋桨" );
        m_PropTypeChoice->add( "直升机螺旋桨" );
        m_PropTypeChoice->value( 0 );
        m_PropTypeChoice->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "旋翼构型:" );
        m_RotorCfgChoice = new Fl_Choice( c2I, ry, c2IW, 24 );
        m_RotorCfgChoice->textsize( 12 );
        m_RotorCfgChoice->add( "单桨" );
        m_RotorCfgChoice->add( "共轴双桨（前后对转）" );
        m_RotorCfgChoice->value( 0 );
        m_RotorCfgChoice->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "直径 D:" );
        m_DiamInput = new Fl_Float_Input( c1I, ry, 134, 24 );
        m_DiamInput->when( FL_WHEN_CHANGED );
        m_DiamInput->callback( ChangedCB, this );
        m_DiamUnitChoice = new Fl_Choice( c1I + 138, ry, 60, 24 );
        m_DiamUnitChoice->add( "mm" ); m_DiamUnitChoice->add( "in" );
        m_DiamUnitChoice->value( 0 );
        m_DiamUnitChoice->callback( DiamUnitCB, this );

        MakeLabel( c2L, ry, c2W, 24, "桨距 P (3／4R):" );
        m_PitchInput = new Fl_Float_Input( c2I, ry, 136, 24 );
        m_PitchInput->when( FL_WHEN_CHANGED );
        m_PitchInput->callback( ChangedCB, this );
        m_PitchUnitChoice = new Fl_Choice( c2I + 140, ry, 60, 24 );
        m_PitchUnitChoice->add( "in" ); m_PitchUnitChoice->add( "mm" );
        m_PitchUnitChoice->value( 0 );
        m_PitchUnitChoice->callback( PitchUnitCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "桨叶数 N:" );
        m_BladesInput = new Fl_Int_Input( c1I, ry, c1IW, 24 );
        m_BladesInput->when( FL_WHEN_CHANGED );
        m_BladesInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "共轴间距 (mm):" );
        m_CoaxSpacingInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_CoaxSpacingInput->when( FL_WHEN_CHANGED );
        m_CoaxSpacingInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "转速 (rpm):" );
        m_RpmInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_RpmInput->when( FL_WHEN_CHANGED );
        m_RpmInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "海拔高度 (m):" );
        m_AltInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_AltInput->when( FL_WHEN_CHANGED );
        m_AltInput->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "前飞 V∞ (m/s):" );
        m_VinfInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_VinfInput->tooltip( "0 = 悬停静态工况；>0 = 前飞推进工况" );
        m_VinfInput->when( FL_WHEN_CHANGED );
        m_VinfInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "整机挂载位置:" );
        m_MountPosChoice = new Fl_Choice( c2I, ry, c2IW, 24 );
        m_MountPosChoice->textsize( 12 );
        m_MountPosChoice->add( "机头拉进（Tractor）" );
        m_MountPosChoice->add( "机尾推进（Pusher）" );
        m_MountPosChoice->value( 0 );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "桨叶翼型:" );
        m_AirfoilChoice = new Fl_Choice( c1I, ry, 516, 24 );
        m_AirfoilChoice->textsize( 11 );
        for ( int i = 0; i < kPropAirfoilCount; ++i ) m_AirfoilChoice->add( kPropAirfoils[i].label );
        m_AirfoilChoice->value( 0 );
        m_AirfoilChoice->callback( ChangedCB, this );

        ry += 30;
        MakeLabel( c1L, ry, c1W, 24, "方案名称:" );
        m_NameInput = new Fl_Input( c1I, ry, 516, 24 );

        ry += 32;
        MakeLabel( c1L, ry, c1W, 24, "目标推力(选填):" );
        m_TargetThrustInput = new Fl_Float_Input( c1I, ry, c1IW, 24 );
        m_TargetThrustInput->tooltip( "留空 = 纯正向计算；填正数 (N) 则自动反推桨距满足目标推力" );
        m_TargetThrustInput->when( FL_WHEN_CHANGED );
        m_TargetThrustInput->callback( ChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "目标功率(选填):" );
        m_TargetPowerInput = new Fl_Float_Input( c2I, ry, c2IW, 24 );
        m_TargetPowerInput->tooltip( "留空 = 纯正向计算；填正数 (W) 则按目标或上限功率反推" );
        m_TargetPowerInput->when( FL_WHEN_CHANGED );
        m_TargetPowerInput->callback( ChangedCB, this );

        ry += 34;
        MakeLabel( c1L, ry, c1W, 24, "快捷预设:" );
        Fl_Button* p1 = new Fl_Button( c1I, ry, 134, 25, "电动示例 20×12 4叶" ); p1->labelsize( 11 ); p1->callback( PresetElectricCB, this );
        Fl_Button* p2 = new Fl_Button( c1I + 140, ry, 134, 25, "无人机桨 16×8 3叶" ); p2->labelsize( 11 ); p2->callback( PresetCompactCB, this );
        Fl_Button* p3 = new Fl_Button( c1I + 280, ry, 108, 25, "共轴双桨示例" ); p3->labelsize( 11 ); p3->callback( PresetCoaxialCB, this );
        Fl_Button* p4 = new Fl_Button( c1I + 394, ry, 76, 25, "重置" ); p4->labelsize( 11 ); p4->callback( ResetAllCB, this );

        ry += 32;
        Fl_Box* tip = new Fl_Box( LX + 14, ry, LW - 28, 24,
            "提示：默认弦长/扭转/厚度按三类桨型 PCHIP 写入 OpenVSP；在“外形滑块”可叠加 14 项精细调形。" );
        tip->labelsize( 11 );
        tip->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        tip->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    g_basic->end();

    // ---- Sub-tab 2: 14 项外形滑块 ----
    Fl_Group* g_shape = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "外形滑块 (14项)" );
    g_shape->labelsize( 12 );
    {
        const int s1 = LX + 8, s2 = LX + 322, lw = 118, sw = 182;
        int ry = LY + 38;
        m_ChordRoot = MakeSlider( s1, ry, lw, sw, 22, "弦长·根部 (×):",  0.40, 1.80, 0.02, 1.0, ChangedCB, this );
        m_ChordMid  = MakeSlider( s2, ry, lw, sw, 22, "弦长·中部 (×):",  0.40, 1.80, 0.02, 1.0, ChangedCB, this );
        ry += 34;
        m_ChordTip  = MakeSlider( s1, ry, lw, sw, 22, "弦长·叶尖 (×):",  0.40, 1.80, 0.02, 1.0, ChangedCB, this );
        m_Precone   = MakeSlider( s2, ry, lw, sw, 22, "预锥角 (°):",   -15.0, 15.0, 0.5,  0.0, ChangedCB, this );
        ry += 34;
        m_TwistRoot = MakeSlider( s1, ry, lw, sw, 22, "扭转·根部 (°):", -15.0, 15.0, 0.5,  0.0, ChangedCB, this );
        m_TwistTip  = MakeSlider( s2, ry, lw, sw, 22, "扭转·叶尖 (°):", -15.0, 15.0, 0.5,  0.0, ChangedCB, this );
        ry += 34;
        m_ThickRoot = MakeSlider( s1, ry, lw, sw, 22, "厚度·根部 (×):",  0.50, 1.80, 0.02, 1.0, ChangedCB, this );
        m_ThickTip  = MakeSlider( s2, ry, lw, sw, 22, "厚度·叶尖 (×):",  0.50, 1.80, 0.02, 1.0, ChangedCB, this );
        ry += 34;
        m_RakeRoot  = MakeSlider( s1, ry, lw, sw, 22, "轴向后掠·根(R):", -0.15, 0.15, 0.01, 0.0, ChangedCB, this );
        m_RakeTip   = MakeSlider( s2, ry, lw, sw, 22, "轴向后掠·尖(R):", -0.15, 0.15, 0.01, 0.0, ChangedCB, this );
        ry += 34;
        m_SweepRoot = MakeSlider( s1, ry, lw, sw, 22, "盘面侧掠·根(R):", -0.15, 0.15, 0.01, 0.0, ChangedCB, this );
        m_SweepTip  = MakeSlider( s2, ry, lw, sw, 22, "盘面侧掠·尖(R):", -0.15, 0.15, 0.01, 0.0, ChangedCB, this );
        ry += 34;
        m_SkewRoot  = MakeSlider( s1, ry, lw, sw, 22, "扫掠角·根 (°):", -15.0, 15.0, 0.5,  0.0, ChangedCB, this );
        m_SkewTip   = MakeSlider( s2, ry, lw, sw, 22, "扫掠角·尖 (°):", -15.0, 15.0, 0.5,  0.0, ChangedCB, this );
        ry += 36;
        Fl_Button* reset_btn = new Fl_Button( LX + 430, ry, 190, 26, "恢复默认外形 (全部重置)" );
        reset_btn->labelsize( 12 );
        reset_btn->callback( ResetShapeCB, this );
        Fl_Box* stip = new Fl_Box( LX + 14, ry, 405, 26,
            "说明：全部默认值（弦长/厚度=1.0、其余=0）时不改变桨型默认曲线。" );
        stip->labelsize( 11 );
        stip->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        stip->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    g_shape->end();

    // ---- Sub-tab 3: 求解与网格参数 ----
    Fl_Group* g_solver = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "求解与网格参数" );
    g_solver->labelsize( 12 );
    {
        const int c1L = LX + 12, c1W = 132, c1I = LX + 148, c1IW = 148;
        const int c2L = LX + 320, c2W = 132, c2I = LX + 456, c2IW = 148;
        int ry = LY + 46;
        MakeLabel( c1L, ry, c1W, 24, "计算圈数 revs:" );
        m_RevsInput = new Fl_Int_Input( c1I, ry, c1IW, 24 );
        MakeLabel( c2L, ry, c2W, 24, "每圈步数 steps:" );
        m_StepsInput = new Fl_Int_Input( c2I, ry, c2IW, 24 );

        ry += 36;
        MakeLabel( c1L, ry, c1W, 24, "尾迹迭代 WakeIters:" );
        m_WakeItersInput = new Fl_Int_Input( c1I, ry, c1IW, 24 );
        MakeLabel( c2L, ry, c2W, 24, "尾迹节点 WakeNodes:" );
        m_WakeNodesInput = new Fl_Int_Input( c2I, ry, c2IW, 24 );

        ry += 36;
        MakeLabel( c1L, ry, c1W, 24, "展向细分 Tess_U:" );
        m_TessUInput = new Fl_Int_Input( c1I, ry, c1IW, 24 );
        MakeLabel( c2L, ry, c2W, 24, "弦向细分 Tess_W:" );
        m_TessWInput = new Fl_Int_Input( c2I, ry, c2IW, 24 );

        ry += 36;
        MakeLabel( c1L, ry, c1W, 24, "CPU 并行线程:" );
        m_CpuInput = new Fl_Int_Input( c1I, ry, c1IW, 24 );

        Fl_Button* rs = new Fl_Button( c2I, ry, c2IW, 25, "恢复求解默认" );
        rs->labelsize( 12 );
        rs->callback( ResetSolverCB, this );

        ry += 48;
        Fl_Box* note = new Fl_Box( LX + 16, ry, LW - 32, 42,
            "说明：活动因子 AF 与设计升力系数 CLi 已按所选桨型默认分布与翼型自动确定。\n"
            "快速预览建议 revs=1~2、steps=16~20；高精度定量收敛建议 revs≥3、steps≥24。" );
        note->labelsize( 11 );
        note->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE | FL_ALIGN_WRAP );
        note->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    g_solver->end();

    m_SubTabs->end();

    // ---- 右侧实时 3D/2D 交互预览、动画生成与 ISA 校核 ----
    m_View3DBtn = new Fl_Button( RX, RY, 84, 22, "3D 预览" );
    m_View3DBtn->labelsize( 11 );
    m_View3DBtn->labelfont( FL_HELVETICA_BOLD );
    m_View3DBtn->color( fl_rgb_color( 219, 234, 254 ) );
    m_View3DBtn->callback( View3DCB, this );

    m_View2DBtn = new Fl_Button( RX + 87, RY, 66, 22, "2D 盘面" );
    m_View2DBtn->labelsize( 11 );
    m_View2DBtn->callback( View2DCB, this );

    m_SpinBtn = new Fl_Button( RX + 157, RY, 70, 22, "▶ 旋转" );
    m_SpinBtn->labelsize( 11 );
    m_SpinBtn->labelfont( FL_HELVETICA_BOLD );
    m_SpinBtn->callback( SpinCB, this );
    m_SpinBtn->tooltip( "实时 30 FPS 旋转当前 3D 螺旋桨（共轴双桨反向对转，可边旋转边拖动换视角）" );

    m_WakeCheck = new Fl_Check_Button( RX + 231, RY, 56, 22, "尾迹" );
    m_WakeCheck->labelsize( 11 );
    m_WakeCheck->value( 1 );
    m_WakeCheck->callback( WakeCB, this );

    m_ResetViewBtn = new Fl_Button( RX + 290, RY, RW - 290, 22, "复位视角" );
    m_ResetViewBtn->labelsize( 11 );
    m_ResetViewBtn->callback( ResetViewCB, this );

    m_Preview = new PropellerPreviewWidget( RX, RY + 25, RW, 198 );

    m_Readout = new Fl_Multiline_Output( RX, RY + 227, RW, 108 );
    m_Readout->textfont( FL_COURIER );
    m_Readout->textsize( 11 );
    m_Readout->color( fl_rgb_color( 248, 250, 252 ) );

    const int bw = ( RW - 6 ) / 2;
    m_QuickModelBtn = new Fl_Button( RX, RY + 339, bw, 28, "快速建模并预览 3D" );
    m_QuickModelBtn->labelsize( 11 );
    m_QuickModelBtn->labelfont( FL_HELVETICA_BOLD );
    m_QuickModelBtn->color( fl_rgb_color( 219, 234, 254 ) );
    m_QuickModelBtn->callback( QuickModelCB, this );
    m_QuickModelBtn->tooltip( "直接构建 OpenVSP PROP 几何并载入主视图（附带 BEMT 即时估算）" );

    m_GenAnimBtn = new Fl_Button( RX + bw + 6, RY + 339, RW - bw - 6, 28, "生成旋转尾迹动画" );
    m_GenAnimBtn->labelsize( 11 );
    m_GenAnimBtn->labelfont( FL_HELVETICA_BOLD );
    m_GenAnimBtn->color( fl_rgb_color( 209, 250, 229 ) );
    m_GenAnimBtn->callback( GenAnimCB, this );
    m_GenAnimBtn->tooltip( "生成 3D 载荷着色与 BEMT 螺旋尾迹旋转动画（MP4 + GIF + 原生内嵌回放）" );

    m_OpenAnimBtn = new Fl_Button( RX, RY + 371, bw, 28, "播放已生成动画…" );
    m_OpenAnimBtn->labelsize( 11 );
    m_OpenAnimBtn->callback( OpenAnimCB, this );
    m_OpenAnimBtn->deactivate();
    m_OpenAnimBtn->tooltip( "在原生 FLTK 内嵌播放器中回放最近生成的螺旋桨 3D 尾迹动画（不弹出网页）" );

    m_SyncPromptBtn = new Fl_Button( RX + bw + 6, RY + 371, RW - bw - 6, 28, "同步到自然语言" );
    m_SyncPromptBtn->labelsize( 11 );
    m_SyncPromptBtn->callback( SyncPromptCB, this );
}

void PropellerForwardPanel::ResetSolverDefaults()
{
    m_RevsInput->value( "2" );
    m_StepsInput->value( "20" );
    m_WakeItersInput->value( "1" );
    m_WakeNodesInput->value( "16" );
    m_CpuInput->value( "4" );
    m_TessUInput->value( "17" );
    m_TessWInput->value( "25" );
}

void PropellerForwardPanel::ResetShapeSliders()
{
    m_ChordRoot->value( 1.0 );
    m_ChordMid->value( 1.0 );
    m_ChordTip->value( 1.0 );
    m_Precone->value( 0.0 );
    m_TwistRoot->value( 0.0 );
    m_TwistTip->value( 0.0 );
    m_ThickRoot->value( 1.0 );
    m_ThickTip->value( 1.0 );
    m_RakeRoot->value( 0.0 );
    m_RakeTip->value( 0.0 );
    m_SweepRoot->value( 0.0 );
    m_SweepTip->value( 0.0 );
    m_SkewRoot->value( 0.0 );
    m_SkewTip->value( 0.0 );
    RefreshLiveCheck();
}

void PropellerForwardPanel::ApplyPreset( int preset_idx )
{
    m_DiamUnitChoice->value( 0 ); m_LastDiamUnit = 0;  // mm
    m_PitchUnitChoice->value( 0 ); m_LastPitchUnit = 0; // in
    m_TargetThrustInput->value( "" );
    m_TargetPowerInput->value( "" );
    ResetSolverDefaults();
    ResetShapeSliders();
    if ( preset_idx == 1 )
    {
        // 16x8 3B 无人机电动桨
        m_PropTypeChoice->value( 0 );
        m_RotorCfgChoice->value( 0 );
        m_DiamInput->value( "406.4" );
        m_PitchInput->value( "8.0" );
        m_BladesInput->value( "3" );
        m_CoaxSpacingInput->value( "120" );
        m_RpmInput->value( "4200" );
        m_AltInput->value( "500" );
        m_VinfInput->value( "0.0" );
        m_AirfoilChoice->value( 2 ); // NACA 4412
        m_NameInput->value( "D16xP8-3B 无人机电动桨" );
    }
    else if ( preset_idx == 2 )
    {
        // 共轴双桨
        m_PropTypeChoice->value( 0 );
        m_RotorCfgChoice->value( 1 );
        m_DiamInput->value( "450" );
        m_PitchInput->value( "9.0" );
        m_BladesInput->value( "3" );
        m_CoaxSpacingInput->value( "100" );
        m_RpmInput->value( "3800" );
        m_AltInput->value( "500" );
        m_VinfInput->value( "0.0" );
        m_AirfoilChoice->value( 0 );
        m_NameInput->value( "Coaxial D450mm-3B 共轴双桨" );
    }
    else
    {
        // 默认电动 20x12 4叶（与参考软件默认一致）
        m_PropTypeChoice->value( 0 );
        m_RotorCfgChoice->value( 0 );
        m_DiamInput->value( "508" );
        m_PitchInput->value( "12.0" );
        m_BladesInput->value( "4" );
        m_CoaxSpacingInput->value( "150" );
        m_RpmInput->value( "3500" );
        m_AltInput->value( "500" );
        m_VinfInput->value( "0.0" );
        m_AirfoilChoice->value( 0 );
        m_NameInput->value( "D20xP12-4B 悬停电动桨" );
    }
    UpdateControlStates();
    RefreshLiveCheck();
}

double PropellerForwardPanel::GetDiameterMeters() const
{
    const bool is_in = ( m_DiamUnitChoice->value() == 1 );
    const double raw = std::max( 0.01, ReadDouble( m_DiamInput, is_in ? 20.0 : 508.0 ) );
    return is_in ? ( raw * 0.0254 ) : ( raw / 1000.0 );
}

double PropellerForwardPanel::GetPitchMeters() const
{
    const bool is_in = ( m_PitchUnitChoice->value() == 0 );
    const double raw = std::max( 0.005, ReadDouble( m_PitchInput, is_in ? 12.0 : 304.8 ) );
    return is_in ? ( raw * 0.0254 ) : ( raw / 1000.0 );
}

void PropellerForwardPanel::UpdateControlStates()
{
    if ( m_RotorCfgChoice->value() == 1 ) m_CoaxSpacingInput->activate();
    else m_CoaxSpacingInput->deactivate();
}

void PropellerForwardPanel::RefreshLiveCheck()
{
    UpdateControlStates();
    const double D = std::max( 0.03, std::min( 3.0, GetDiameterMeters() ) );
    const double R = 0.5 * D;
    const double P = std::max( 0.01, std::min( 2.0, GetPitchMeters() ) );
    const int B = std::max( 2, std::min( 12, ReadInt( m_BladesInput, 4 ) ) );
    const double rpm = ClampD( ReadDouble( m_RpmInput, 3500.0 ), 100.0, 60000.0 );
    const double alt = ClampD( ReadDouble( m_AltInput, 500.0 ), -500.0, 20000.0 );
    const double vinf = std::max( 0.0, ReadDouble( m_VinfInput, 0.0 ) );
    const double coax_mm = ReadDouble( m_CoaxSpacingInput, 150.0 );
    const bool coax = ( m_RotorCfgChoice->value() == 1 );

    const IsaAtm atm = ComputeIsa( alt );
    const double omega = rpm * 2.0 * kPi / 60.0;
    const double v_tip = omega * R;
    const double tip_mach = v_tip / atm.a;
    const double beta34 = std::atan( P / std::max( 2.0 * kPi * 0.75 * R, 1e-6 ) ) * 180.0 / kPi;
    const double area = kPi * R * R;
    const double J = vinf / std::max( ( rpm / 60.0 ) * D, 1e-6 );

    const bool shape_changed =
        std::fabs( m_ChordRoot->value() - 1.0 ) > 1e-4 || std::fabs( m_ChordMid->value() - 1.0 ) > 1e-4 ||
        std::fabs( m_ChordTip->value() - 1.0 ) > 1e-4 || std::fabs( m_ThickRoot->value() - 1.0 ) > 1e-4 ||
        std::fabs( m_ThickTip->value() - 1.0 ) > 1e-4 || std::fabs( m_TwistRoot->value() ) > 1e-4 ||
        std::fabs( m_TwistTip->value() ) > 1e-4 || std::fabs( m_RakeRoot->value() ) > 1e-4 ||
        std::fabs( m_RakeTip->value() ) > 1e-4 || std::fabs( m_SweepRoot->value() ) > 1e-4 ||
        std::fabs( m_SweepTip->value() ) > 1e-4 || std::fabs( m_SkewRoot->value() ) > 1e-4 ||
        std::fabs( m_SkewTip->value() ) > 1e-4 || std::fabs( m_Precone->value() ) > 1e-4;

    std::ostringstream out;
    out << "直径/半径  : " << Fmt( D * 1000.0, 1 ) << " mm / R=" << Fmt( R, 3 ) << " m\n";
    out << "3/4R桨距角 : " << Fmt( beta34, 2 ) << " deg  前进比 J : " << Fmt( J, 3 ) << "\n";
    out << "叶尖速度   : " << Fmt( v_tip, 1 ) << " m/s   叶尖 Ma  : " << Fmt( tip_mach, 3 );
    if ( tip_mach > 0.78 ) out << " [超临界!]";
    out << "\n";
    out << "盘面积 A   : " << Fmt( area, 4 ) << " m^2  ISA ρ    : " << Fmt( atm.rho, 4 ) << " kg/m^3\n";
    out << "旋翼构型   : " << ( coax ? ( "共轴双桨 (间距 " + Fmt( coax_mm, 0 ) + " mm)" ) : "单桨" ) << "\n";
    out << "外形滑块   : " << ( shape_changed ? "已自定义调形（建模生效）" : "桨型默认曲线" );
    const double tt = ReadDouble( m_TargetThrustInput, 0.0 );
    const double tp = ReadDouble( m_TargetPowerInput, 0.0 );
    if ( tt > 0.0 || tp > 0.0 )
    {
        out << "\n目标反推   : ";
        if ( tt > 0.0 ) out << "T=" << Fmt( tt, 1 ) << " N ";
        if ( tp > 0.0 ) out << "P=" << Fmt( tp, 1 ) << " W";
    }
    m_Readout->value( out.str().c_str() );

    m_Preview->prop_type_idx = m_PropTypeChoice->value();
    m_Preview->coaxial = coax;
    m_Preview->blades = B;
    m_Preview->diameter_m = D;
    m_Preview->pitch_m = P;
    m_Preview->coax_spacing_m = std::max( 0.02, coax_mm / 1000.0 );
    m_Preview->chord_root = m_ChordRoot->value();
    m_Preview->chord_mid = m_ChordMid->value();
    m_Preview->chord_tip = m_ChordTip->value();
    m_Preview->twist_root = m_TwistRoot->value();
    m_Preview->twist_tip = m_TwistTip->value();
    m_Preview->thick_root = m_ThickRoot->value();
    m_Preview->thick_tip = m_ThickTip->value();
    m_Preview->precone_deg = m_Precone->value();
    m_Preview->rake_root = m_RakeRoot->value();
    m_Preview->rake_tip = m_RakeTip->value();
    m_Preview->sweep_root = m_SweepRoot->value();
    m_Preview->sweep_tip = m_SweepTip->value();
    m_Preview->skew_root = m_SkewRoot->value();
    m_Preview->skew_tip = m_SkewTip->value();
    m_Preview->rpm = ClampD( ReadDouble( m_RpmInput, 3500.0 ), 100.0, 60000.0 );
    m_Preview->vinf_ms = std::max( 0.0, ReadDouble( m_VinfInput, 0.0 ) );
    m_Preview->show_wake = ( m_WakeCheck && m_WakeCheck->value() != 0 );
    m_Preview->redraw();
}

std::string PropellerForwardPanel::BuildForwardParamsJson( bool quick_model_only, bool generate_animation_only ) const
{
    static const char* kPropTypes[] = { "electric", "fuel", "helicopter" };
    const int pt_i = std::max( 0, std::min( 2, m_PropTypeChoice->value() ) );
    const int af_i = std::max( 0, std::min( kPropAirfoilCount - 1, m_AirfoilChoice->value() ) );
    const bool coax = ( m_RotorCfgChoice->value() == 1 );
    const double D = std::max( 0.03, std::min( 3.0, GetDiameterMeters() ) );
    const double P = std::max( 0.01, std::min( 2.0, GetPitchMeters() ) );
    const int B = std::max( 2, std::min( 12, ReadInt( m_BladesInput, 4 ) ) );
    const double coax_m = std::max( 0.01, std::min( 2.0, ReadDouble( m_CoaxSpacingInput, 150.0 ) / 1000.0 ) );
    const double rpm = ClampD( ReadDouble( m_RpmInput, 3500.0 ), 100.0, 60000.0 );
    const double alt = ClampD( ReadDouble( m_AltInput, 500.0 ), -500.0, 20000.0 );
    const double vinf = std::max( 0.0, ReadDouble( m_VinfInput, 0.0 ) );
    const std::string name = m_NameInput && m_NameInput->value() ? TrimStr( m_NameInput->value() ) : "";
    const double tt = ReadDouble( m_TargetThrustInput, 0.0 );
    const double tp = ReadDouble( m_TargetPowerInput, 0.0 );

    std::ostringstream ss;
    ss << std::fixed << std::setprecision( 5 );
    ss << "{\n";
    ss << "    \"prop_type\": \"" << kPropTypes[pt_i] << "\",\n";
    ss << "    \"rotor_config\": \"" << ( coax ? "coaxial" : "single" ) << "\",\n";
    ss << "    \"coaxial_spacing_m\": " << coax_m << ",\n";
    ss << "    \"airfoil\": \"" << kPropAirfoils[af_i].key << "\",\n";
    ss << "    \"diameter_m\": " << D << ",\n";
    ss << "    \"blade_count\": " << B << ",\n";
    ss << "    \"pitch_m\": " << P << ",\n";
    ss << "    \"altitude_m\": " << alt << ",\n";
    ss << "    \"rpm\": " << rpm << ",\n";
    ss << "    \"vinf_ms\": " << vinf << ",\n";
    ss << "    \"name\": \"" << JsonEsc( name ) << "\",\n";
    ss << "    \"mount_position\": \"" << ( m_MountPosChoice->value() == 1 ? "pusher" : "tractor" ) << "\",\n";
    if ( tt > 0.0 ) ss << "    \"target_thrust_n\": " << tt << ",\n";
    if ( tp > 0.0 ) ss << "    \"target_power_w\": " << tp << ",\n";
    ss << "    \"advanced\": {\n";
    ss << "      \"vinf_ms\": " << vinf << ",\n";
    ss << "      \"revs\": " << std::max( 1, std::min( 20, ReadInt( m_RevsInput, 2 ) ) ) << ",\n";
    ss << "      \"steps_per_rev\": " << std::max( 8, std::min( 180, ReadInt( m_StepsInput, 20 ) ) ) << ",\n";
    ss << "      \"wake_iters\": " << std::max( 1, std::min( 20, ReadInt( m_WakeItersInput, 1 ) ) ) << ",\n";
    ss << "      \"wake_nodes\": " << std::max( 8, std::min( 256, ReadInt( m_WakeNodesInput, 16 ) ) ) << ",\n";
    ss << "      \"n_cpu\": " << std::max( 1, std::min( 64, ReadInt( m_CpuInput, 4 ) ) ) << ",\n";
    ss << "      \"tess_u\": " << std::max( 5, std::min( 121, ReadInt( m_TessUInput, 17 ) ) ) << ",\n";
    ss << "      \"tess_w\": " << std::max( 5, std::min( 121, ReadInt( m_TessWInput, 25 ) ) ) << "\n";
    ss << "    },\n";
    ss << "    \"shape\": {\n";
    ss << "      \"chord_root\": " << m_ChordRoot->value() << ",\n";
    ss << "      \"chord_mid\": " << m_ChordMid->value() << ",\n";
    ss << "      \"chord_tip\": " << m_ChordTip->value() << ",\n";
    ss << "      \"twist_root\": " << m_TwistRoot->value() << ",\n";
    ss << "      \"twist_tip\": " << m_TwistTip->value() << ",\n";
    ss << "      \"thickness_root\": " << m_ThickRoot->value() << ",\n";
    ss << "      \"thickness_tip\": " << m_ThickTip->value() << ",\n";
    ss << "      \"rake_root\": " << m_RakeRoot->value() << ",\n";
    ss << "      \"rake_tip\": " << m_RakeTip->value() << ",\n";
    ss << "      \"sweep_root\": " << m_SweepRoot->value() << ",\n";
    ss << "      \"sweep_tip\": " << m_SweepTip->value() << ",\n";
    ss << "      \"skew_root\": " << m_SkewRoot->value() << ",\n";
    ss << "      \"skew_tip\": " << m_SkewTip->value() << ",\n";
    ss << "      \"precone_deg\": " << m_Precone->value() << "\n";
    ss << "    },\n";
    ss << "    \"generate_animation_only\": " << ( generate_animation_only ? "true" : "false" ) << ",\n";
    ss << "    \"quick_model_only\": " << ( quick_model_only ? "true" : "false" ) << "\n";
    ss << "  }";
    return ss.str();
}

std::string PropellerForwardPanel::BuildNaturalLanguageSummary() const
{
    static const char* kPtCn[] = { "电动螺旋桨", "油动螺旋桨", "直升机螺旋桨" };
    const int pt_i = std::max( 0, std::min( 2, m_PropTypeChoice->value() ) );
    const int af_i = std::max( 0, std::min( kPropAirfoilCount - 1, m_AirfoilChoice->value() ) );
    const bool coax = ( m_RotorCfgChoice->value() == 1 );
    std::ostringstream ss;
    ss << "设计一副" << ( coax ? "共轴双桨" : "单桨" ) << kPtCn[pt_i]
       << "，直径 " << Fmt( GetDiameterMeters() * 1000.0, 1 ) << " mm，"
       << ReadInt( m_BladesInput, 4 ) << " 叶，桨距 " << Fmt( GetPitchMeters() * 1000.0, 1 ) << " mm，"
       << "转速 " << Fmt( ReadDouble( m_RpmInput, 3500.0 ), 0 ) << " rpm，"
       << "海拔 " << Fmt( ReadDouble( m_AltInput, 500.0 ), 0 ) << " m";
    if ( coax ) ss << "，共轴间距 " << Fmt( ReadDouble( m_CoaxSpacingInput, 150.0 ), 0 ) << " mm";
    if ( ReadDouble( m_VinfInput, 0.0 ) > 0.1 ) ss << "，前飞速度 " << Fmt( ReadDouble( m_VinfInput, 0.0 ), 1 ) << " m/s";
    if ( af_i > 0 && af_i < kPropAirfoilCount - 1 ) ss << "，采用 " << kPropAirfoils[af_i].key << " 翼型";
    if ( ReadDouble( m_TargetThrustInput, 0.0 ) > 0.0 ) ss << "，目标推力 " << Fmt( ReadDouble( m_TargetThrustInput, 0.0 ), 1 ) << " N";
    if ( ReadDouble( m_TargetPowerInput, 0.0 ) > 0.0 ) ss << "，目标功率 " << Fmt( ReadDouble( m_TargetPowerInput, 0.0 ), 1 ) << " W";
    ss << "。请完成 OpenVSP PROP 参数化建模、VSPAERO 非定常计算与 BEMT 校核，并生成设计报告。";
    return ss.str();
}

void PropellerForwardPanel::DiamUnitCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    const int u = p->m_DiamUnitChoice->value();
    if ( u != p->m_LastDiamUnit )
    {
        const std::string raw = ( p->m_DiamInput && p->m_DiamInput->value() ) ? TrimStr( p->m_DiamInput->value() ) : "";
        if ( !raw.empty() )
        {
            const double def_v = ( p->m_LastDiamUnit == 1 ) ? 20.0 : 508.0;
            const double v = ReadDouble( p->m_DiamInput, def_v );
            const double conv = ( u == 1 ) ? ( v / 25.4 ) : ( v * 25.4 );
            p->m_DiamInput->value( Fmt( conv, u == 1 ? 2 : 1 ).c_str() );
        }
        p->m_LastDiamUnit = u;
    }
    p->RefreshLiveCheck();
}

void PropellerForwardPanel::PitchUnitCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    const int u = p->m_PitchUnitChoice->value();
    if ( u != p->m_LastPitchUnit )
    {
        const std::string raw = ( p->m_PitchInput && p->m_PitchInput->value() ) ? TrimStr( p->m_PitchInput->value() ) : "";
        if ( !raw.empty() )
        {
            const double def_v = ( p->m_LastPitchUnit == 0 ) ? 12.0 : 304.8;
            const double v = ReadDouble( p->m_PitchInput, def_v );
            const double conv = ( u == 1 ) ? ( v * 25.4 ) : ( v / 25.4 );
            p->m_PitchInput->value( Fmt( conv, u == 1 ? 1 : 2 ).c_str() );
        }
        p->m_LastPitchUnit = u;
    }
    p->RefreshLiveCheck();
}

void PropellerForwardPanel::ChangedCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->RefreshLiveCheck(); }
void PropellerForwardPanel::PresetElectricCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ApplyPreset( 0 ); }
void PropellerForwardPanel::PresetCompactCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ApplyPreset( 1 ); }
void PropellerForwardPanel::PresetCoaxialCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ApplyPreset( 2 ); }
void PropellerForwardPanel::ResetAllCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ApplyPreset( 0 ); }
void PropellerForwardPanel::ResetShapeCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ResetShapeSliders(); }
void PropellerForwardPanel::ResetSolverCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ResetSolverDefaults(); }
void PropellerForwardPanel::QuickModelCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    if ( p && p->m_Cbs.on_quick_model ) p->m_Cbs.on_quick_model();
}
void PropellerForwardPanel::GenAnimCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    if ( p && p->m_Cbs.on_prop_generate_animation ) p->m_Cbs.on_prop_generate_animation();
}
void PropellerForwardPanel::OpenAnimCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    if ( p ) p->OpenAnimationPlayer();
}
void PropellerForwardPanel::SyncPromptCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    if ( p && p->m_Cbs.on_sync_prompt ) p->m_Cbs.on_sync_prompt( p->BuildNaturalLanguageSummary() );
}
void PropellerForwardPanel::SetPreview3D( bool enable_3d )
{
    if ( m_Preview ) { m_Preview->view_3d = enable_3d; m_Preview->redraw(); }
    if ( m_View3DBtn && m_View2DBtn )
    {
        m_View3DBtn->color( enable_3d ? fl_rgb_color( 219, 234, 254 ) : FL_BACKGROUND_COLOR );
        m_View3DBtn->labelfont( enable_3d ? FL_HELVETICA_BOLD : FL_HELVETICA );
        m_View2DBtn->color( !enable_3d ? fl_rgb_color( 219, 234, 254 ) : FL_BACKGROUND_COLOR );
        m_View2DBtn->labelfont( !enable_3d ? FL_HELVETICA_BOLD : FL_HELVETICA );
        m_View3DBtn->redraw();
        m_View2DBtn->redraw();
    }
}
void PropellerForwardPanel::StopSpin()
{
    m_Spinning = false;
    Fl::remove_timeout( SpinTimerCB, this );
    if ( m_SpinBtn ) { m_SpinBtn->label( "▶ 旋转" ); m_SpinBtn->redraw(); }
}
void PropellerForwardPanel::ToggleSpin()
{
    if ( m_Spinning )
    {
        StopSpin();
    }
    else
    {
        m_Spinning = true;
        m_LastSpinTime = std::chrono::steady_clock::now();
        if ( m_SpinBtn ) { m_SpinBtn->label( "⏸ 暂停" ); m_SpinBtn->redraw(); }
        Fl::remove_timeout( SpinTimerCB, this );
        Fl::add_timeout( 0.033, SpinTimerCB, this );
    }
}
void PropellerForwardPanel::OnSpinTick()
{
    if ( !m_Spinning || !visible_r() )
    {
        StopSpin();
        return;
    }
    const auto now = std::chrono::steady_clock::now();
    const double elapsed = std::chrono::duration<double>( now - m_LastSpinTime ).count();
    m_LastSpinTime = now;
    const double dt = ClampD( elapsed, 0.005, 0.25 );
    if ( m_Preview )
    {
        m_Preview->spin_angle = std::fmod( m_Preview->spin_angle + dt * ( 0.14 / 0.033 ), 2.0 * kPi );
        m_Preview->redraw();
    }
    Fl::repeat_timeout( 0.033, SpinTimerCB, this );
}
void PropellerForwardPanel::SetLastAnimation( const std::string& preview_bin, const std::string& mp4_path, const std::string& gif_path )
{
    m_LastAnimBin = preview_bin;
    m_LastAnimMp4 = mp4_path;
    m_LastAnimGif = gif_path;
    if ( m_OpenAnimBtn )
    {
        if ( !m_LastAnimBin.empty() ) m_OpenAnimBtn->activate();
        else m_OpenAnimBtn->deactivate();
    }
}
void PropellerForwardPanel::OpenAnimationPlayer()
{
    if ( m_LastAnimBin.empty() )
    {
        if ( m_Cbs.on_status ) m_Cbs.on_status( "请先点击“生成旋转尾迹动画”或运行螺旋桨正向计算。", true );
        return;
    }
    if ( !PropellerAnimPlayerWindow::GetInstance()->LoadAndShow( m_LastAnimBin, m_LastAnimMp4, m_LastAnimGif ) )
    {
        if ( m_Cbs.on_status ) m_Cbs.on_status( "无法加载动画预览帧: " + m_LastAnimBin, true );
    }
}
void PropellerForwardPanel::View3DCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->SetPreview3D( true ); }
void PropellerForwardPanel::View2DCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->SetPreview3D( false ); }
void PropellerForwardPanel::SpinCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->ToggleSpin(); }
void PropellerForwardPanel::WakeCB( Fl_Widget*, void* d ) { static_cast<PropellerForwardPanel*>( d )->RefreshLiveCheck(); }
void PropellerForwardPanel::ResetViewCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    if ( p && p->m_Preview ) p->m_Preview->ResetCamera();
}
void PropellerForwardPanel::SpinTimerCB( void* d )
{
    auto* p = static_cast<PropellerForwardPanel*>( d );
    if ( p ) p->OnSpinTick();
}

// ===========================================================================
// 3. AirfoilForwardPanel 实现
// ===========================================================================
namespace
{
struct QuickAirfoilPreset
{
    const char* label;
    const char* source;
    const char* key;
};
const QuickAirfoilPreset kQuickAirfoils[] = {
    { "Clark Y (UIUC 通用经典)",      "library", "clarky" },
    { "NACA 2412 (4位解析)",          "naca4",   "2412" },
    { "NACA 4412 (4位高升力)",        "naca4",   "4412" },
    { "NACA 0012 (4位对称)",          "naca4",   "0012" },
    { "MH 45 (UIUC 飞翼反曲)",        "library", "mh45" },
    { "MH 60 (UIUC 飞翼低阻)",        "library", "mh60" },
    { "SD7037 (UIUC 低Re滑翔)",       "library", "sd7037" },
    { "SD7062 (UIUC 无人机)",         "library", "sd7062" },
    { "Eppler E193 (UIUC 低Re)",      "library", "e193" },
    { "Eppler E387 (UIUC 低Re)",      "library", "e387" },
    { "S1223 (UIUC 超高升力)",        "library", "s1223" },
    { "FX 63-137 (UIUC STOL)",        "library", "fx63137" },
    { "HS 522 (UIUC 飞翼)",           "library", "hs522" },
    { "AG24 (UIUC 滑翔机)",           "library", "ag24" },
    { "RAF-6 (UIUC 经典螺旋桨)",      "library", "raf6" },
};
const int kQuickAirfoilCount = static_cast<int>( sizeof( kQuickAirfoils ) / sizeof( kQuickAirfoils[0] ) );

const char* kFamilyKeys[] = { "", "naca", "wortmann_fx", "eppler", "hq", "goe", "selig_drela_ag", "mh", "du_nrel", "rotor", "other" };
const char* kFamilyLabels[] = { "全部家族", "NACA", "Wortmann FX", "Eppler", "HQ", "GOE", "Selig-Drela", "MH", "DU-NREL", "旋翼", "其它" };
} // namespace

AirfoilForwardPanel::AirfoilForwardPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs )
    : Fl_Group( X, Y, W, H ), m_Cbs( std::move( cbs ) )
{
    BuildUI();
    LoadSelectedAirfoil( "naca4", "2412" );
    end();
}

void AirfoilForwardPanel::BuildUI()
{
    const int X = x(), Y = y(), W = w(), H = h();
    const int LX = X + 6, LY = Y + 6, LW = 640, LH = H - 12;
    const int RX = X + 654, RY = Y + 6, RW = W - 660;

    m_SubTabs = new Fl_Tabs( LX, LY, LW, LH );
    m_SubTabs->labelsize( 12 );

    // ---- Sub-tab 1: 翼型库与选型 (1647 UIUC + NACA4 + .dat) ----
    Fl_Group* g_lib = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "翼型库与选型" );
    g_lib->labelsize( 12 );
    {
        int ry = LY + 32;
        MakeLabel( LX + 6, ry, 76, 24, "NACA4位:" );
        m_NacaInput = new Fl_Input( LX + 86, ry, 62, 24 );
        m_NacaInput->value( "2412" );
        m_GenNacaBtn = new Fl_Button( LX + 152, ry, 72, 24, "生成NACA" );
        m_GenNacaBtn->labelsize( 11 );
        m_GenNacaBtn->callback( GenNacaCB, this );

        MakeLabel( LX + 230, ry, 64, 24, "常用快捷:" );
        m_QuickAirfoilChoice = new Fl_Choice( LX + 298, ry, 212, 24 );
        m_QuickAirfoilChoice->textsize( 11 );
        for ( int i = 0; i < kQuickAirfoilCount; ++i ) m_QuickAirfoilChoice->add( kQuickAirfoils[i].label );
        m_QuickAirfoilChoice->value( 1 );
        m_QuickAirfoilChoice->callback( QuickChoiceCB, this );

        m_LoadDatBtn = new Fl_Button( LX + 516, ry, 112, 24, "打开本地 .dat…" );
        m_LoadDatBtn->labelsize( 11 );
        m_LoadDatBtn->callback( ChooseDatCB, this );

        ry += 30;
        MakeLabel( LX + 6, ry, 42, 24, "搜索:" );
        m_SearchInput = new Fl_Input( LX + 50, ry, 114, 24 );
        m_SearchInput->when( FL_WHEN_CHANGED );
        m_SearchInput->callback( FilterCB, this );

        MakeLabel( LX + 166, ry, 38, 24, "家族:" );
        m_FamilyChoice = new Fl_Choice( LX + 206, ry, 102, 24 );
        m_FamilyChoice->textsize( 11 );
        for ( int i = 0; i < 11; ++i ) m_FamilyChoice->add( kFamilyLabels[i] );
        m_FamilyChoice->value( 0 );
        m_FamilyChoice->callback( FilterCB, this );

        MakeLabel( LX + 310, ry, 54, 24, "厚度%:" );
        m_ThickMinInput = new Fl_Float_Input( LX + 366, ry, 42, 24 ); m_ThickMinInput->value( "4" );
        m_ThickMaxInput = new Fl_Float_Input( LX + 412, ry, 42, 24 ); m_ThickMaxInput->value( "30" );

        MakeLabel( LX + 456, ry, 52, 24, "弯度%:" );
        m_CamberMinInput = new Fl_Float_Input( LX + 510, ry, 40, 24 ); m_CamberMinInput->value( "-5" );
        m_CamberMaxInput = new Fl_Float_Input( LX + 554, ry, 40, 24 ); m_CamberMaxInput->value( "15" );

        m_FilterBtn = new Fl_Button( LX + 598, ry, 34, 24, "筛" );
        m_FilterBtn->labelsize( 11 );
        m_FilterBtn->callback( FilterCB, this );

        ry += 30;
        m_LibBrowser = new Fl_Hold_Browser( LX + 10, ry, LW - 20, 250 );
        m_LibBrowser->textfont( FL_COURIER );
        m_LibBrowser->textsize( 11 );
        m_LibBrowser->callback( BrowserCB, this );

        ry += 254;
        m_LibStatusBox = new Fl_Box( LX + 10, ry, LW - 20, 22, "点击翼型行即可即时加载坐标并在右侧 1:1 等比例预览" );
        m_LibStatusBox->labelsize( 11 );
        m_LibStatusBox->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        m_LibStatusBox->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    g_lib->end();

    // ---- Sub-tab 2: 气动工况与优化 (XFOIL / PARSEC-10 GA) ----
    Fl_Group* g_cond = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "XFOIL 工况与优化" );
    g_cond->labelsize( 12 );
    {
        const int c1L = LX + 10, c1W = 114, c1I = LX + 128, c1IW = 172;
        const int c2L = LX + 318, c2W = 114, c2I = LX + 436, c2IW = 184;
        int ry = LY + 38;

        MakeLabel( c1L, ry, c1W, 24, "正向计算模式:" );
        m_ModeChoice = new Fl_Choice( c1I, ry, 492, 24 );
        m_ModeChoice->textsize( 12 );
        m_ModeChoice->add( "正向 XFOIL 气动极线分析（导出 .dat + 极线 CSV + .vsp3 + 报告）" );
        m_ModeChoice->add( "几何修型 + XFOIL 基准／修型对比分析（含前后缘襟翼）" );
        m_ModeChoice->add( "PARSEC-10 遗传算法优化（真实 XFOIL 评估）" );
        m_ModeChoice->value( 0 );
        m_ModeChoice->callback( CondChangedCB, this );

        ry += 34;
        MakeLabel( c1L, ry, c1W, 24, "雷诺数 Re:" );
        m_ReInput = new Fl_Float_Input( c1I, ry, c1IW, 24 ); m_ReInput->value( "500000" );
        m_ReInput->when( FL_WHEN_CHANGED ); m_ReInput->callback( CondChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "马赫数 Mach:" );
        m_MachInput = new Fl_Float_Input( c2I, ry, c2IW, 24 ); m_MachInput->value( "0.06" );
        m_MachInput->when( FL_WHEN_CHANGED ); m_MachInput->callback( CondChangedCB, this );

        ry += 32;
        MakeLabel( c1L, ry, c1W, 24, "转捩 Ncrit:" );
        m_NcritInput = new Fl_Float_Input( c1I, ry, c1IW, 24 ); m_NcritInput->value( "9.0" );
        m_NcritInput->when( FL_WHEN_CHANGED ); m_NcritInput->callback( CondChangedCB, this );

        MakeLabel( c2L, ry, c2W, 24, "设计迎角 (°):" );
        m_AlphaDesignInput = new Fl_Float_Input( c2I, ry, c2IW, 24 ); m_AlphaDesignInput->value( "4.0" );
        m_AlphaDesignInput->when( FL_WHEN_CHANGED ); m_AlphaDesignInput->callback( CondChangedCB, this );

        ry += 32;
        MakeLabel( c1L, ry, c1W, 24, "α min (°):" );
        m_AlphaMinInput = new Fl_Float_Input( c1I, ry, 78, 24 ); m_AlphaMinInput->value( "-4.0" );
        MakeLabel( c1I + 80, ry, 34, 24, "max:" );
        m_AlphaMaxInput = new Fl_Float_Input( c1I + 116, ry, 78, 24 ); m_AlphaMaxInput->value( "14.0" );

        MakeLabel( c2L, ry, c2W, 24, "迎角步长 (°):" );
        m_AlphaStepInput = new Fl_Float_Input( c2I, ry, c2IW, 24 ); m_AlphaStepInput->value( "1.0" );

        ry += 42;
        Fl_Box* ga_hdr = new Fl_Box( LX + 16, ry, LW - 32, 20,
            "PARSEC-10 遗传算法优化设置（选择优化模式或点击底部“遗传算法优化”时生效）" );
        ga_hdr->labelfont( FL_HELVETICA_BOLD );
        ga_hdr->labelsize( 12 );
        ga_hdr->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

        ry += 28;
        MakeLabel( c1L, ry, c1W, 24, "权重 w_LD:" );
        m_WLdInput = new Fl_Float_Input( c1I, ry, c1IW, 24 ); m_WLdInput->value( "6.0" );
        MakeLabel( c2L, ry, c2W, 24, "权重 w_CLmax:" );
        m_WClInput = new Fl_Float_Input( c2I, ry, c2IW, 24 ); m_WClInput->value( "3.0" );

        ry += 32;
        MakeLabel( c1L, ry, c1W, 24, "力矩惩罚 w_Cm:" );
        m_WCmInput = new Fl_Float_Input( c1I, ry, c1IW, 24 ); m_WCmInput->value( "1.0" );
        MakeLabel( c2L, ry, c2W, 24, "目标厚度 (%):" );
        m_OptThickInput = new Fl_Float_Input( c2I, ry, c2IW, 24 ); m_OptThickInput->value( "12.0" );

        ry += 32;
        MakeLabel( c1L, ry, c1W, 24, "种群规模:" );
        m_OptPopInput = new Fl_Int_Input( c1I, ry, c1IW, 24 ); m_OptPopInput->value( "6" );
        MakeLabel( c2L, ry, c2W, 24, "迭代代数:" );
        m_OptGenInput = new Fl_Int_Input( c2I, ry, c2IW, 24 ); m_OptGenInput->value( "3" );
    }
    g_cond->end();

    // ---- Sub-tab 3: 几何修型与前后缘襟翼 ----
    Fl_Group* g_mod = new Fl_Group( LX + 2, LY + 24, LW - 4, LH - 26, "几何修型与襟翼" );
    g_mod->labelsize( 12 );
    {
        const int s1 = LX + 8, s2 = LX + 322, lw = 114, sw = 186;
        int ry = LY + 38;
        m_CamberDelta  = MakeSlider( s1, ry, lw, sw, 22, "弯度增量 (%):", -5.0,  5.0, 0.1, 0.0, ModChangedCB, this );
        m_CamberXDelta = MakeSlider( s2, ry, lw, sw, 22, "弯度峰位 (%):", -20.0, 20.0, 1.0, 0.0, ModChangedCB, this );
        ry += 34;
        m_ThickDelta   = MakeSlider( s1, ry, lw, sw, 22, "厚度增量 (%):", -6.0,  8.0, 0.1, 0.0, ModChangedCB, this );
        m_ThickXDelta  = MakeSlider( s2, ry, lw, sw, 22, "厚度峰位 (%):", -20.0, 20.0, 1.0, 0.0, ModChangedCB, this );

        ry += 38;
        m_TeGapCheck = new Fl_Check_Button( s1 + 10, ry, 108, 22, "后缘缝隙" );
        m_TeGapCheck->labelsize( 11 ); m_TeGapCheck->callback( ModChangedCB, this );
        m_TeGapSlider = new Fl_Hor_Value_Slider( s1 + 122, ry, 182, 22 );
        m_TeGapSlider->bounds( 0.0, 4.0 ); m_TeGapSlider->step( 0.1 ); m_TeGapSlider->value( 0.5 );
        m_TeGapSlider->textsize( 11 ); m_TeGapSlider->when( FL_WHEN_CHANGED ); m_TeGapSlider->callback( ModChangedCB, this );

        m_LeRadCheck = new Fl_Check_Button( s2 + 8, ry, 110, 22, "前缘半径缩放" );
        m_LeRadCheck->labelsize( 11 ); m_LeRadCheck->callback( ModChangedCB, this );
        m_LeRatioSlider = new Fl_Hor_Value_Slider( s2 + 122, ry, 182, 22 );
        m_LeRatioSlider->bounds( 0.5, 2.0 ); m_LeRatioSlider->step( 0.05 ); m_LeRatioSlider->value( 1.2 );
        m_LeRatioSlider->textsize( 11 ); m_LeRatioSlider->when( FL_WHEN_CHANGED ); m_LeRatioSlider->callback( ModChangedCB, this );

        ry += 32;
        m_LeBlendSlider = MakeSlider( s2, ry, lw, sw, 22, "前缘过渡区(%):", 2.0, 25.0, 1.0, 8.0, ModChangedCB, this );

        ry += 36;
        m_LeFlapCheck = new Fl_Check_Button( s1 + 10, ry, 108, 22, "前缘襟翼 (°)" );
        m_LeFlapCheck->labelsize( 11 ); m_LeFlapCheck->callback( ModChangedCB, this );
        m_LeFlapAngle = new Fl_Hor_Value_Slider( s1 + 122, ry, 182, 22 );
        m_LeFlapAngle->bounds( -25.0, 25.0 ); m_LeFlapAngle->step( 0.5 ); m_LeFlapAngle->value( 0.0 );
        m_LeFlapAngle->textsize( 11 ); m_LeFlapAngle->when( FL_WHEN_CHANGED ); m_LeFlapAngle->callback( ModChangedCB, this );
        m_LeHingeX = MakeSlider( s2, ry, lw, sw, 22, "前缘铰链(%c):", 5.0, 35.0, 1.0, 15.0, ModChangedCB, this );

        ry += 34;
        m_TeFlapCheck = new Fl_Check_Button( s1 + 10, ry, 108, 22, "后缘襟翼 (°)" );
        m_TeFlapCheck->labelsize( 11 ); m_TeFlapCheck->callback( ModChangedCB, this );
        m_TeFlapAngle = new Fl_Hor_Value_Slider( s1 + 122, ry, 182, 22 );
        m_TeFlapAngle->bounds( -25.0, 25.0 ); m_TeFlapAngle->step( 0.5 ); m_TeFlapAngle->value( 0.0 );
        m_TeFlapAngle->textsize( 11 ); m_TeFlapAngle->when( FL_WHEN_CHANGED ); m_TeFlapAngle->callback( ModChangedCB, this );
        m_TeHingeX = MakeSlider( s2, ry, lw, sw, 22, "后缘铰链(%c):", 55.0, 90.0, 1.0, 75.0, ModChangedCB, this );

        ry += 44;
        Fl_Button* reset_btn = new Fl_Button( LX + 440, ry, 180, 26, "重置全部修型参数" );
        reset_btn->labelsize( 12 );
        reset_btn->callback( ResetModCB, this );
        Fl_Box* mtip = new Fl_Box( LX + 14, ry, 418, 26,
            "说明：拖动滑块或启用前后缘刚性铰链襟翼，右侧 1:1 等比例轮廓即时更新。" );
        mtip->labelsize( 11 );
        mtip->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );
        mtip->labelcolor( fl_rgb_color( 71, 85, 105 ) );
    }
    g_mod->end();

    m_SubTabs->end();

    // ---- 右侧等比例 2D 翼型预览与属性 ----
    Fl_Box* pv_title = new Fl_Box( RX, RY, RW, 18, "等比例翼型轮廓实时预览（原生内嵌）" );
    pv_title->labelfont( FL_HELVETICA_BOLD );
    pv_title->labelsize( 12 );
    pv_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    m_Preview = new AirfoilPreviewWidget( RX, RY + 20, RW, 228 );

    Fl_Box* chk_title = new Fl_Box( RX, RY + 252, RW, 18, "实时几何属性与工况摘要" );
    chk_title->labelfont( FL_HELVETICA_BOLD );
    chk_title->labelsize( 12 );
    chk_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    m_Readout = new Fl_Multiline_Output( RX, RY + 272, RW, 90 );
    m_Readout->textfont( FL_COURIER );
    m_Readout->textsize( 11 );
    m_Readout->color( fl_rgb_color( 248, 250, 252 ) );

    m_QuickModelBtn = new Fl_Button( RX, RY + 368, 224, 30, "快速建模并预览 3D (~1s)" );
    m_QuickModelBtn->labelsize( 12 );
    m_QuickModelBtn->labelfont( FL_HELVETICA_BOLD );
    m_QuickModelBtn->color( fl_rgb_color( 219, 234, 254 ) );
    m_QuickModelBtn->callback( QuickModelCB, this );
    m_QuickModelBtn->tooltip( "立即导出 .dat 并生成 OpenVSP 翼段预览或写入已上传案例的机翼/桨叶" );

    m_SyncPromptBtn = new Fl_Button( RX + 232, RY + 368, RW - 232, 30, "同步到自然语言" );
    m_SyncPromptBtn->labelsize( 11 );
    m_SyncPromptBtn->callback( SyncPromptCB, this );
}

void AirfoilForwardPanel::EnsureLibraryLoaded()
{
    if ( !m_LibraryLoaded )
    {
        LoadLibraryFromDisk();
        PopulateBrowser();
    }
}

void AirfoilForwardPanel::LoadLibraryFromDisk()
{
    m_Library.clear();
    std::string ai_dir = m_Cbs.resolve_ai_dir ? m_Cbs.resolve_ai_dir() : "";
    if ( ai_dir.empty() ) return;
    std::string dir = ai_dir + "\\assets\\airfoils_uiuc";
    WIN32_FIND_DATAW fd{};
    HANDLE h = FindFirstFileW( WidenUtf8( dir + "\\*.dat" ).c_str(), &fd );
    if ( h == INVALID_HANDLE_VALUE )
    {
        m_LibStatusBox->copy_label( "未找到本地 UIUC 翼型库目录（可使用 NACA4 生成或打开本地 .dat）" );
        return;
    }
    m_LibraryLoaded = true;
    do
    {
        if ( fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY ) continue;
        const std::string fname = NarrowUtf8( fd.cFileName );
        if ( fname.size() <= 4 ) continue;
        AirfoilLibEntry e;
        e.name = fname.substr( 0, fname.size() - 4 );
        e.path = dir + "\\" + fname;

        // 快速读取首行描述与粗略几何厚度/弯度
        std::vector<std::pair<double, double>> pts;
        std::string desc;
        if ( ParseDatFile( e.path, pts, desc ) )
        {
            double mt = 0, mtx = 0, mc = 0, mcx = 0, tg = 0;
            ComputeAirfoilMetrics( pts, mt, mtx, mc, mcx, tg );
            e.description = desc;
            e.family = ClassifyAirfoilFamily( e.name, desc );
            e.thickness = mt;
            e.camber = mc;
            e.valid = ( mt >= 0.02 && mt <= 0.45 && std::fabs( mc ) <= 0.25 && tg <= 0.08 );
            if ( e.valid ) m_Library.push_back( std::move( e ) );
        }
    }
    while ( FindNextFileW( h, &fd ) );
    FindClose( h );

    std::sort( m_Library.begin(), m_Library.end(),
               []( const AirfoilLibEntry& a, const AirfoilLibEntry& b )
               { return LowerStr( a.name ) < LowerStr( b.name ); } );
}

void AirfoilForwardPanel::PopulateBrowser()
{
    m_LibBrowser->clear();
    m_FilteredIndices.clear();
    const std::string q = LowerStr( m_SearchInput && m_SearchInput->value() ? TrimStr( m_SearchInput->value() ) : "" );
    const int fam_i = std::max( 0, std::min( 10, m_FamilyChoice->value() ) );
    const std::string fam = kFamilyKeys[fam_i];
    const double tmin = ReadDouble( m_ThickMinInput, 0.0 ) / 100.0;
    const double tmax = ReadDouble( m_ThickMaxInput, 60.0 ) / 100.0;
    const double cmin = ReadDouble( m_CamberMinInput, -20.0 ) / 100.0;
    const double cmax = ReadDouble( m_CamberMaxInput, 30.0 ) / 100.0;

    int shown = 0;
    int total_matched = 0;
    for ( size_t i = 0; i < m_Library.size(); ++i )
    {
        const AirfoilLibEntry& e = m_Library[i];
        if ( !fam.empty() && e.family != fam ) continue;
        if ( e.thickness < tmin || e.thickness > tmax ) continue;
        if ( e.camber < cmin || e.camber > cmax ) continue;
        if ( !q.empty() )
        {
            const std::string hay = LowerStr( e.name + " " + e.description );
            if ( hay.find( q ) == std::string::npos ) continue;
        }
        ++total_matched;
        if ( shown < 400 )
        {
            // 按 UTF-8 字符边界安全截断描述，避免切断多字节字符
            std::string short_desc = e.description;
            if ( short_desc.size() > 36 )
            {
                size_t cut = 36;
                while ( cut > 0 && ( static_cast<unsigned char>( short_desc[cut] ) & 0xC0 ) == 0x80 )
                {
                    --cut;
                }
                short_desc.resize( cut );
            }
            char row[256];
            std::snprintf( row, sizeof( row ), "%-14s | t=%5.1f%% | c=%+5.1f%% | %s",
                           e.name.c_str(), e.thickness * 100.0, e.camber * 100.0, short_desc.c_str() );
            if ( row[0] == '@' )
            {
                const std::string esc = std::string( "@." ) + row;
                m_LibBrowser->add( esc.c_str() );
            }
            else
            {
                m_LibBrowser->add( row );
            }
            m_FilteredIndices.push_back( static_cast<int>( i ) );
            ++shown;
        }
    }
    std::string st = "UIUC 翼型库共 " + std::to_string( m_Library.size() ) + " 款有效翼型；当前匹配 " +
                     std::to_string( total_matched ) + " 款（显示前 " + std::to_string( shown ) + " 条）";
    m_LibStatusBox->copy_label( st.c_str() );
    m_LibStatusBox->redraw();
}

bool AirfoilForwardPanel::LoadSelectedAirfoil( const std::string& source,
                                               const std::string& name_or_code,
                                               const std::string& file_path )
{
    if ( source == "naca4" )
    {
        std::string digits;
        for ( char c : name_or_code )
        {
            if ( std::isdigit( static_cast<unsigned char>( c ) ) ) digits.push_back( c );
        }
        if ( digits.empty() ) digits = "2412";
        while ( digits.size() < 4 ) digits.insert( digits.begin(), '0' );
        if ( digits.size() > 4 ) digits = digits.substr( 0, 4 );
        m_CurrentSource = source;
        m_CurrentNacaCode = digits;
        m_CurrentName = "NACA " + digits;
        m_CurrentDatPath.clear();
        m_BasePoints = GenerateNaca4Points( digits, 121 );
    }
    else if ( source == "upload" )
    {
        if ( file_path.empty() ) return false;
        std::vector<std::pair<double, double>> tmp_pts;
        std::string desc;
        if ( !ParseDatFile( file_path, tmp_pts, desc ) )
        {
            return false;
        }
        m_CurrentSource = source;
        m_CurrentDatPath = file_path;
        m_CurrentName = name_or_code.empty() ? "custom_airfoil" : name_or_code;
        m_CurrentNacaCode.clear();
        m_BasePoints = std::move( tmp_pts );
    }
    else // library
    {
        EnsureLibraryLoaded();
        std::string target_path = file_path;
        if ( target_path.empty() )
        {
            const std::string low = LowerStr( name_or_code );
            for ( const auto& e : m_Library )
            {
                if ( LowerStr( e.name ) == low ) { target_path = e.path; break; }
            }
        }
        std::vector<std::pair<double, double>> tmp_pts;
        std::string desc;
        if ( target_path.empty() || !ParseDatFile( target_path, tmp_pts, desc ) )
        {
            return false;
        }
        m_CurrentSource = source;
        m_CurrentName = name_or_code;
        m_CurrentDatPath.clear();
        m_CurrentNacaCode.clear();
        m_BasePoints = std::move( tmp_pts );
    }
    ComputeAirfoilMetrics( m_BasePoints, m_BaseThick, m_BaseThickX, m_BaseCamber, m_BaseCamberX, m_BaseTeGap );
    RefreshPreviewAndReadout();
    return true;
}

bool AirfoilForwardPanel::HasActiveModification() const
{
    if ( std::fabs( m_CamberDelta->value() ) > 1e-4 || std::fabs( m_CamberXDelta->value() ) > 1e-4 ||
         std::fabs( m_ThickDelta->value() ) > 1e-4 || std::fabs( m_ThickXDelta->value() ) > 1e-4 )
        return true;
    if ( m_TeGapCheck->value() || m_LeRadCheck->value() ) return true;
    if ( m_LeFlapCheck->value() && std::fabs( m_LeFlapAngle->value() ) > 1e-4 ) return true;
    if ( m_TeFlapCheck->value() && std::fabs( m_TeFlapAngle->value() ) > 1e-4 ) return true;
    return false;
}

void AirfoilForwardPanel::ApplyModificationToPreview()
{
    m_ModPoints = m_BasePoints;
    m_ModSplits.clear();
    m_ModThick = m_BaseThick;
    m_ModCamber = m_BaseCamber;
    if ( !HasActiveModification() || m_BasePoints.size() < 10 ) return;

    // 先在向心样条空间对基准翼型密采样，避免稀疏 .dat 在修型与弯厚峰位平移时出现折线拐点
    const auto dense_base = SmoothAirfoilLoop( m_BasePoints, {}, 520.0 );
    std::vector<std::pair<double, double>> up, lo;
    SplitSurfaces( dense_base.size() >= 16 ? dense_base : m_BasePoints, up, lo );
    if ( up.size() < 5 || lo.size() < 5 ) return;

    const int N = 121;
    std::vector<double> xq( N ), yu( N ), yl( N ), c_arr( N ), t_arr( N );
    for ( int i = 0; i < N; ++i )
    {
        xq[i] = 0.5 * ( 1.0 - std::cos( kPi * i / ( N - 1 ) ) );
        yu[i] = LinInterp( up, xq[i] );
        yl[i] = LinInterp( lo, xq[i] );
        c_arr[i] = 0.5 * ( yu[i] + yl[i] );
        t_arr[i] = 0.5 * ( yu[i] - yl[i] );
    }

    const double cd = m_CamberDelta->value() / 100.0;
    const double cxd = m_CamberXDelta->value() / 100.0;
    const double td = m_ThickDelta->value() / 100.0;
    const double txd = m_ThickXDelta->value() / 100.0;

    auto warp = []( double x, double x_old, double x_new )
    {
        x_old = std::max( 0.05, std::min( 0.95, x_old ) );
        x_new = std::max( 0.05, std::min( 0.95, x_new ) );
        if ( std::fabs( x_new - x_old ) < 1e-5 ) return x;
        if ( x <= x_new ) return ( x / x_new ) * x_old;
        return x_old + ( x - x_new ) / ( 1.0 - x_new ) * ( 1.0 - x_old );
    };

    std::vector<std::pair<double, double>> c_prof( N ), t_prof( N );
    for ( int i = 0; i < N; ++i ) { c_prof[i] = { xq[i], c_arr[i] }; t_prof[i] = { xq[i], t_arr[i] }; }

    const double c_pk = m_BaseCamber;
    const double t_pk = std::max( 0.5 * m_BaseThick, 1e-4 );
    for ( int i = 0; i < N; ++i )
    {
        double c_val = c_arr[i];
        if ( std::fabs( cd ) > 1e-6 || std::fabs( cxd ) > 1e-6 )
        {
            const double xw = warp( xq[i], m_BaseCamberX, m_BaseCamberX + cxd );
            if ( std::fabs( c_pk ) > 1e-4 ) c_val = ( c_pk + cd ) * ( LinInterp( c_prof, xw ) / c_pk );
            else c_val = cd * 4.0 * xw * ( 1.0 - xw );
        }
        double t_val = t_arr[i];
        if ( std::fabs( td ) > 1e-6 || std::fabs( txd ) > 1e-6 )
        {
            const double xw = warp( xq[i], m_BaseThickX, m_BaseThickX + txd );
            t_val = std::max( 0.002, t_pk + 0.5 * td ) * ( LinInterp( t_prof, xw ) / t_pk );
        }
        yu[i] = c_val + t_val;
        yl[i] = c_val - t_val;
    }

    if ( m_TeGapCheck->value() )
    {
        const double gap = m_TeGapSlider->value() / 100.0;
        const double g0 = yu[N - 1] - yl[N - 1];
        const double d = 0.5 * ( gap - g0 );
        for ( int i = 0; i < N; ++i )
        {
            const double s = std::max( 0.0, std::min( 1.0, ( xq[i] - 0.45 ) / 0.55 ) );
            const double w = s * s * ( 3.0 - 2.0 * s );
            yu[i] += d * w;
            yl[i] -= d * w;
        }
    }

    std::vector<double> xu = xq, xl = xq;
    if ( m_LeRadCheck->value() )
    {
        const double ratio = m_LeRatioSlider->value();
        const double blend = m_LeBlendSlider->value() / 100.0;
        for ( int i = 0; i < N; ++i )
        {
            const double s = std::max( 0.0, std::min( 1.0, ( blend - xq[i] ) / std::max( blend, 1e-4 ) ) );
            const double w = s * s * ( 3.0 - 2.0 * s );
            const double k = 1.0 + ( ratio - 1.0 ) * w;
            yu[i] *= k;
            yl[i] *= k;
        }
    }

    std::vector<uint8_t> u_hinge( static_cast<size_t>( N ), 0 );
    std::vector<uint8_t> l_hinge( static_cast<size_t>( N ), 0 );

    auto insert_hinge_pt = []( std::vector<double>& xs, std::vector<double>& ys,
                               std::vector<uint8_t>& hflags, double hx )
    {
        for ( size_t i = 0; i < xs.size(); ++i )
        {
            if ( std::fabs( xs[i] - hx ) < 1e-5 )
            {
                hflags[i] = 1;
                return;
            }
        }
        std::vector<std::pair<double, double>> surf;
        surf.reserve( xs.size() );
        for ( size_t i = 0; i < xs.size(); ++i ) surf.push_back( { xs[i], ys[i] } );
        const double hy = LinInterp( surf, hx );
        for ( size_t i = 0; i + 1 < xs.size(); ++i )
        {
            if ( xs[i] < hx && hx < xs[i + 1] )
            {
                xs.insert( xs.begin() + static_cast<ptrdiff_t>( i + 1 ), hx );
                ys.insert( ys.begin() + static_cast<ptrdiff_t>( i + 1 ), hy );
                hflags.insert( hflags.begin() + static_cast<ptrdiff_t>( i + 1 ), 1 );
                return;
            }
        }
    };

    auto apply_rigid_flap = [&]( std::vector<double>& ux, std::vector<double>& uy, std::vector<uint8_t>& uh,
                                 std::vector<double>& lx, std::vector<double>& ly, std::vector<uint8_t>& lh,
                                 double angle_deg, double hx, bool le_side )
    {
        insert_hinge_pt( ux, uy, uh, hx );
        insert_hinge_pt( lx, ly, lh, hx );
        std::vector<std::pair<double, double>> us, ls;
        for ( size_t i = 0; i < ux.size(); ++i ) us.push_back( { ux[i], uy[i] } );
        for ( size_t i = 0; i < lx.size(); ++i ) ls.push_back( { lx[i], ly[i] } );
        const double py_piv = 0.5 * ( LinInterp( us, hx ) + LinInterp( ls, hx ) );
        const double th = ( le_side ? angle_deg : -angle_deg ) * kPi / 180.0;
        const double ct = std::cos( th ), st = std::sin( th );
        auto rot = [&]( std::vector<double>& xs, std::vector<double>& ys, const std::vector<uint8_t>& hflags )
        {
            for ( size_t i = 0; i < xs.size(); ++i )
            {
                if ( hflags[i] ) continue;
                const bool in_seg = le_side ? ( xs[i] < hx - 1e-9 ) : ( xs[i] > hx + 1e-9 );
                if ( in_seg )
                {
                    const double dx = xs[i] - hx, dy = ys[i] - py_piv;
                    xs[i] = hx + dx * ct - dy * st;
                    ys[i] = py_piv + dx * st + dy * ct;
                }
            }
        };
        rot( ux, uy, uh );
        rot( lx, ly, lh );
    };

    if ( m_LeFlapCheck->value() && std::fabs( m_LeFlapAngle->value() ) > 1e-4 )
    {
        apply_rigid_flap( xu, yu, u_hinge, xl, yl, l_hinge, m_LeFlapAngle->value(), m_LeHingeX->value() / 100.0, true );
    }
    if ( m_TeFlapCheck->value() && std::fabs( m_TeFlapAngle->value() ) > 1e-4 )
    {
        apply_rigid_flap( xu, yu, u_hinge, xl, yl, l_hinge, m_TeFlapAngle->value(), m_TeHingeX->value() / 100.0, false );
    }

    m_ModPoints.clear();
    m_ModSplits.clear();
    m_ModPoints.reserve( xu.size() + xl.size() );
    for ( int i = static_cast<int>( xu.size() ) - 1; i >= 0; --i )
    {
        const size_t idx = static_cast<size_t>( i );
        if ( u_hinge[idx] ) m_ModSplits.push_back( m_ModPoints.size() );
        m_ModPoints.push_back( { xu[idx], yu[idx] } );
    }
    for ( size_t i = 1; i < xl.size(); ++i )
    {
        if ( l_hinge[i] ) m_ModSplits.push_back( m_ModPoints.size() );
        m_ModPoints.push_back( { xl[i], yl[i] } );
    }

    double mt = 0, mtx = 0, mc = 0, mcx = 0, tg = 0;
    ComputeAirfoilMetrics( m_ModPoints, mt, mtx, mc, mcx, tg );
    m_ModThick = mt;
    m_ModCamber = mc;
}

void AirfoilForwardPanel::RefreshPreviewAndReadout()
{
    ApplyModificationToPreview();
    const bool modified = HasActiveModification();

    m_Preview->title_name = m_CurrentName;
    m_Preview->base_pts = m_BasePoints;
    m_Preview->mod_pts = m_ModPoints;
    m_Preview->mod_splits = m_ModSplits;
    m_Preview->base_thick = m_BaseThick;
    m_Preview->base_camber = m_BaseCamber;
    m_Preview->show_mod = modified;
    m_Preview->le_flap = ( m_LeFlapCheck->value() != 0 && std::fabs( m_LeFlapAngle->value() ) > 1e-4 );
    m_Preview->le_hinge_x = m_LeHingeX->value() / 100.0;
    m_Preview->te_flap = ( m_TeFlapCheck->value() != 0 && std::fabs( m_TeFlapAngle->value() ) > 1e-4 );
    m_Preview->te_hinge_x = m_TeHingeX->value() / 100.0;
    m_Preview->redraw();

    std::ostringstream out;
    out << "当前翼型 : " << m_CurrentName << "  (" << m_CurrentSource << ")\n";
    out << "基准厚度 : " << Fmt( m_BaseThick * 100.0, 2 ) << "% @ x=" << Fmt( m_BaseThickX * 100.0, 1 ) << "%\n";
    out << "基准弯度 : " << Fmt( m_BaseCamber * 100.0, 2 ) << "% @ x=" << Fmt( m_BaseCamberX * 100.0, 1 ) << "%\n";
    if ( modified )
    {
        out << "修型后   : t=" << Fmt( m_ModThick * 100.0, 2 ) << "%  c=" << Fmt( m_ModCamber * 100.0, 2 ) << "%";
        if ( m_Preview->le_flap ) out << "  LE襟翼" << Fmt( m_LeFlapAngle->value(), 1 ) << "°";
        if ( m_Preview->te_flap ) out << "  TE襟翼" << Fmt( m_TeFlapAngle->value(), 1 ) << "°";
        if ( m_ModeChoice && m_ModeChoice->value() == 0 ) out << " [仅分析模式未启用修型]";
        out << "\n";
    }
    else
    {
        out << "几何修型 : 未启用（保持基准轮廓）\n";
    }
    out << "XFOIL工况: Re=" << Fmt( ReadDouble( m_ReInput, 500000.0 ), 0 )
        << "  Ma=" << Fmt( ReadDouble( m_MachInput, 0.06 ), 2 )
        << "  α=" << Fmt( ReadDouble( m_AlphaDesignInput, 4.0 ), 1 ) << "°";
    m_Readout->value( out.str().c_str() );
}

void AirfoilForwardPanel::ResetModifications()
{
    m_CamberDelta->value( 0.0 );
    m_CamberXDelta->value( 0.0 );
    m_ThickDelta->value( 0.0 );
    m_ThickXDelta->value( 0.0 );
    m_TeGapCheck->value( 0 );
    m_TeGapSlider->value( 0.5 );
    m_LeRadCheck->value( 0 );
    m_LeRatioSlider->value( 1.2 );
    m_LeBlendSlider->value( 8.0 );
    m_LeFlapCheck->value( 0 );
    m_LeFlapAngle->value( 0.0 );
    m_LeHingeX->value( 15.0 );
    m_TeFlapCheck->value( 0 );
    m_TeFlapAngle->value( 0.0 );
    m_TeHingeX->value( 75.0 );
    RefreshPreviewAndReadout();
}

std::string AirfoilForwardPanel::BuildForwardParamsJson( bool quick_model_only ) const
{
    const char* mode_str = "analyze";
    if ( m_ModeChoice->value() == 2 ) mode_str = "optimize";
    else if ( m_ModeChoice->value() == 1 ) mode_str = "modify";

    std::ostringstream ss;
    ss << std::fixed << std::setprecision( 5 );
    ss << "{\n";
    ss << "    \"source\": \"" << JsonEsc( m_CurrentSource ) << "\",\n";
    ss << "    \"airfoil_name\": \"" << JsonEsc( m_CurrentName ) << "\",\n";
    ss << "    \"naca_code\": \"" << JsonEsc( m_CurrentNacaCode ) << "\",\n";
    if ( !m_CurrentDatPath.empty() )
    {
        ss << "    \"dat_path\": \"" << JsonEsc( m_CurrentDatPath ) << "\",\n";
    }
    ss << "    \"airfoil_mode\": \"" << mode_str << "\",\n";
    ss << "    \"conditions\": {\n";
    ss << "      \"reynolds\": " << std::max( 1000.0, ReadDouble( m_ReInput, 500000.0 ) ) << ",\n";
    ss << "      \"mach\": " << ClampD( ReadDouble( m_MachInput, 0.06 ), 0.0, 0.85 ) << ",\n";
    ss << "      \"ncrit\": " << ClampD( ReadDouble( m_NcritInput, 9.0 ), 1.0, 15.0 ) << ",\n";
    ss << "      \"alpha_start\": " << ReadDouble( m_AlphaMinInput, -4.0 ) << ",\n";
    ss << "      \"alpha_end\": " << ReadDouble( m_AlphaMaxInput, 14.0 ) << ",\n";
    ss << "      \"alpha_step\": " << std::max( 0.1, ReadDouble( m_AlphaStepInput, 1.0 ) ) << ",\n";
    ss << "      \"design_alpha\": " << ReadDouble( m_AlphaDesignInput, 4.0 ) << "\n";
    ss << "    },\n";
    ss << "    \"modify_params\": {\n";
    ss << "      \"camber_delta\": " << ( m_CamberDelta->value() / 100.0 ) << ",\n";
    ss << "      \"camber_x_delta\": " << ( m_CamberXDelta->value() / 100.0 ) << ",\n";
    ss << "      \"thickness_delta\": " << ( m_ThickDelta->value() / 100.0 ) << ",\n";
    ss << "      \"thickness_x_delta\": " << ( m_ThickXDelta->value() / 100.0 ) << ",\n";
    ss << "      \"te_gap_enabled\": " << ( m_TeGapCheck->value() ? "true" : "false" ) << ",\n";
    ss << "      \"te_gap\": " << ( m_TeGapSlider->value() / 100.0 ) << ",\n";
    ss << "      \"le_radius_enabled\": " << ( m_LeRadCheck->value() ? "true" : "false" ) << ",\n";
    ss << "      \"le_ratio\": " << m_LeRatioSlider->value() << ",\n";
    ss << "      \"le_blend\": " << ( m_LeBlendSlider->value() / 100.0 ) << ",\n";
    ss << "      \"le_flap_enabled\": " << ( m_LeFlapCheck->value() ? "true" : "false" ) << ",\n";
    ss << "      \"le_flap_angle\": " << m_LeFlapAngle->value() << ",\n";
    ss << "      \"le_hinge_x\": " << ( m_LeHingeX->value() / 100.0 ) << ",\n";
    ss << "      \"te_flap_enabled\": " << ( m_TeFlapCheck->value() ? "true" : "false" ) << ",\n";
    ss << "      \"te_flap_angle\": " << m_TeFlapAngle->value() << ",\n";
    ss << "      \"te_hinge_x\": " << ( m_TeHingeX->value() / 100.0 ) << "\n";
    ss << "    },\n";
    ss << "    \"opt_params\": {\n";
    ss << "      \"w_ld\": " << ReadDouble( m_WLdInput, 6.0 ) << ",\n";
    ss << "      \"w_clmax\": " << ReadDouble( m_WClInput, 3.0 ) << ",\n";
    ss << "      \"w_cm\": " << ReadDouble( m_WCmInput, 1.0 ) << ",\n";
    ss << "      \"target_thickness\": " << ( ReadDouble( m_OptThickInput, 12.0 ) / 100.0 ) << ",\n";
    ss << "      \"population_size\": " << std::max( 4, ReadInt( m_OptPopInput, 6 ) ) << ",\n";
    ss << "      \"generations\": " << std::max( 2, ReadInt( m_OptGenInput, 3 ) ) << ",\n";
    ss << "      \"seed\": 42\n";
    ss << "    },\n";
    ss << "    \"quick_model_only\": " << ( quick_model_only ? "true" : "false" ) << "\n";
    ss << "  }";
    return ss.str();
}

std::string AirfoilForwardPanel::BuildNaturalLanguageSummary() const
{
    std::ostringstream ss;
    ss << "基于 " << m_CurrentName << " 翼型，在雷诺数 "
       << Fmt( ReadDouble( m_ReInput, 500000.0 ), 0 )
       << "、马赫数 " << Fmt( ReadDouble( m_MachInput, 0.06 ), 2 )
       << "、设计迎角 " << Fmt( ReadDouble( m_AlphaDesignInput, 4.0 ), 1 ) << " 度工况下";
    if ( m_ModeChoice->value() == 2 )
    {
        ss << "执行 PARSEC-10 遗传算法优化（目标厚度约 " << Fmt( ReadDouble( m_OptThickInput, 12.0 ), 1 ) << "%）";
    }
    else if ( HasActiveModification() )
    {
        ss << "执行几何修型";
        if ( std::fabs( m_CamberDelta->value() ) > 0.05 )
            ss << "（弯度变化 " << Fmt( m_CamberDelta->value(), 1 ) << "%）";
        if ( std::fabs( m_ThickDelta->value() ) > 0.05 )
            ss << "（厚度变化 " << Fmt( m_ThickDelta->value(), 1 ) << "%）";
        if ( m_TeFlapCheck->value() && std::fabs( m_TeFlapAngle->value() ) > 0.1 )
            ss << "、后缘襟翼偏转 " << Fmt( m_TeFlapAngle->value(), 1 ) << " 度";
        ss << "并进行 XFOIL 气动对比分析";
    }
    else
    {
        ss << "执行 XFOIL 气动极线分析（迎角 " << Fmt( ReadDouble( m_AlphaMinInput, -4.0 ), 1 )
           << " 到 " << Fmt( ReadDouble( m_AlphaMaxInput, 14.0 ), 1 ) << " 度）";
    }
    ss << "，导出 .dat 坐标、OpenVSP 预览模型与设计报告。";
    return ss.str();
}

void AirfoilForwardPanel::FilterCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    p->EnsureLibraryLoaded();
    p->PopulateBrowser();
}

void AirfoilForwardPanel::BrowserCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    const int line = p->m_LibBrowser->value();
    if ( line >= 1 && static_cast<size_t>( line - 1 ) < p->m_FilteredIndices.size() )
    {
        const int idx = p->m_FilteredIndices[static_cast<size_t>( line - 1 )];
        if ( idx >= 0 && static_cast<size_t>( idx ) < p->m_Library.size() )
        {
            const AirfoilLibEntry& e = p->m_Library[static_cast<size_t>( idx )];
            p->LoadSelectedAirfoil( "library", e.name, e.path );
        }
    }
}

void AirfoilForwardPanel::QuickChoiceCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    const int i = std::max( 0, std::min( kQuickAirfoilCount - 1, p->m_QuickAirfoilChoice->value() ) );
    if ( std::string( kQuickAirfoils[i].source ) == "naca4" )
    {
        p->m_NacaInput->value( kQuickAirfoils[i].key );
    }
    p->LoadSelectedAirfoil( kQuickAirfoils[i].source, kQuickAirfoils[i].key );
}

void AirfoilForwardPanel::GenNacaCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    const std::string code = p->m_NacaInput && p->m_NacaInput->value() ? TrimStr( p->m_NacaInput->value() ) : "2412";
    p->LoadSelectedAirfoil( "naca4", code );
}

void AirfoilForwardPanel::ChooseDatCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    Fl_Native_File_Chooser chooser;
    chooser.title( "选择翼型坐标文件 (.dat / .af)" );
    chooser.type( Fl_Native_File_Chooser::BROWSE_FILE );
    chooser.filter( "翼型坐标文件\t*.dat;*.af;*.txt\n所有文件\t*.*" );
    if ( chooser.show() != 0 || !chooser.filename() ) return;
    const std::string path = chooser.filename();
    const size_t slash = path.find_last_of( "\\/" );
    std::string stem = ( slash == std::string::npos ) ? path : path.substr( slash + 1 );
    const size_t dot = stem.find_last_of( '.' );
    if ( dot != std::string::npos ) stem = stem.substr( 0, dot );
    if ( p->LoadSelectedAirfoil( "upload", stem, path ) )
    {
        if ( p->m_Cbs.on_status ) p->m_Cbs.on_status( "已加载自定义翼型: " + path, false );
    }
    else
    {
        if ( p->m_Cbs.on_status ) p->m_Cbs.on_status( "加载自定义翼型失败（格式无效或超过 2 MB）: " + path, true );
    }
}

void AirfoilForwardPanel::ModChangedCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    if ( p->HasActiveModification() && p->m_ModeChoice->value() == 0 )
    {
        p->m_ModeChoice->value( 1 ); // 自动切换到“修型+对比分析”
    }
    p->RefreshPreviewAndReadout();
}

void AirfoilForwardPanel::ResetModCB( Fl_Widget*, void* d )
{
    static_cast<AirfoilForwardPanel*>( d )->ResetModifications();
}

void AirfoilForwardPanel::CondChangedCB( Fl_Widget*, void* d )
{
    static_cast<AirfoilForwardPanel*>( d )->RefreshPreviewAndReadout();
}

void AirfoilForwardPanel::QuickModelCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    if ( p && p->m_Cbs.on_quick_model ) p->m_Cbs.on_quick_model();
}

void AirfoilForwardPanel::SyncPromptCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AirfoilForwardPanel*>( d );
    if ( p && p->m_Cbs.on_sync_prompt ) p->m_Cbs.on_sync_prompt( p->BuildNaturalLanguageSummary() );
}

// ===========================================================================
// AIForwardHost：三领域正向设计面板统一托管容器
// ===========================================================================
AIForwardHost::AIForwardHost( int X, int Y, int W, int H, AIForwardCallbacks cbs )
    : Fl_Group( X, Y, W, H )
{
    m_AircraftPanel  = new AircraftForwardPanel( X, Y, W, H, cbs );
    m_PropellerPanel = new PropellerForwardPanel( X, Y, W, H, cbs );
    m_AirfoilPanel   = new AirfoilForwardPanel( X, Y, W, H, cbs );
    end();
    SetDomain( "aircraft" );
}

void AIForwardHost::SetDomain( const std::string& domain )
{
    if ( domain == "propeller" ) m_Domain = "propeller";
    else if ( domain == "airfoil" ) m_Domain = "airfoil";
    else m_Domain = "aircraft";

    if ( m_Domain != "propeller" && m_PropellerPanel ) m_PropellerPanel->StopSpin();

    m_AircraftPanel->hide();
    m_PropellerPanel->hide();
    m_AirfoilPanel->hide();

    if ( m_Domain == "propeller" )
    {
        m_PropellerPanel->show();
        m_PropellerPanel->RefreshLiveCheck();
    }
    else if ( m_Domain == "airfoil" )
    {
        m_AirfoilPanel->show();
        m_AirfoilPanel->EnsureLibraryLoaded();
        m_AirfoilPanel->RefreshPreviewAndReadout();
    }
    else
    {
        m_AircraftPanel->show();
        m_AircraftPanel->RefreshLiveCheck();
    }
    redraw();
}

std::string AIForwardHost::BuildForwardParamsJson( bool quick_model_only, bool generate_animation_only ) const
{
    if ( m_Domain == "propeller" ) return m_PropellerPanel->BuildForwardParamsJson( quick_model_only, generate_animation_only );
    if ( m_Domain == "airfoil" )   return m_AirfoilPanel->BuildForwardParamsJson( quick_model_only );
    return m_AircraftPanel->BuildForwardParamsJson( quick_model_only );
}

void AIForwardHost::StopPropellerSpin()
{
    if ( m_PropellerPanel ) m_PropellerPanel->StopSpin();
}

void AIForwardHost::SetPropellerAnimation( const std::string& preview_bin, const std::string& mp4_path, const std::string& gif_path )
{
    if ( m_PropellerPanel ) m_PropellerPanel->SetLastAnimation( preview_bin, mp4_path, gif_path );
}

void AIForwardHost::OpenPropellerAnimationPlayer()
{
    if ( m_PropellerPanel ) m_PropellerPanel->OpenAnimationPlayer();
}

std::string AIForwardHost::BuildAircraftForwardParamsJson( bool quick_model_only ) const
{
    return m_AircraftPanel ? m_AircraftPanel->BuildForwardParamsJson( quick_model_only ) : "{}";
}

AircraftSnapParams AIForwardHost::GetAircraftSnapshot() const
{
    return m_AircraftPanel ? m_AircraftPanel->GetSnapshot() : AircraftSnapParams{};
}

std::string AIForwardHost::BuildNaturalLanguageSummary() const
{
    if ( m_Domain == "propeller" ) return m_PropellerPanel->BuildNaturalLanguageSummary();
    if ( m_Domain == "airfoil" )   return m_AirfoilPanel->BuildNaturalLanguageSummary();
    return m_AircraftPanel->BuildNaturalLanguageSummary();
}

// ===========================================================================
// 4. 原生 FLTK 动稳定性可视化画布（时域响应曲线 + 3D 姿态 / s 平面极点图）
// ===========================================================================
namespace
{

const char* kDynDistKeys[] = {
    "elevator_pulse", "aileron_pulse", "rudder_pulse", "gust_vertical", "gust_lateral"
};
const char* kDynDistLabels[] = {
    "升降舵脉冲（俯仰）",
    "副翼脉冲（滚转）",
    "方向舵脉冲（偏航）",
    "纵向阵风（垂直）",
    "侧向阵风（侧滑）"
};
const char* kDynModeKeys[] = {
    "short_period", "phugoid", "roll", "spiral", "dutch_roll"
};
const char* kDynModeShortLabels[] = {
    "短周期", "长周期", "滚转  ", "螺旋  ", "荷兰滚"
};
const char* kDynModeChoiceLabels[] = {
    "纵向1 · 短周期（俯仰振荡）",
    "纵向2 · 长周期（浮沉）",
    "横航1 · 滚转衰减",
    "横航2 · 螺旋模态",
    "横航3 · 荷兰滚"
};

std::string MilShort( const std::string& mil )
{
    if ( mil.find( "Level 1" ) != std::string::npos ) return "L1";
    if ( mil.find( "Level 2" ) != std::string::npos ) return "L2";
    if ( mil.find( "Level 3" ) != std::string::npos ) return "L3";
    if ( mil.find( "发散" ) != std::string::npos || mil.find( "不满足" ) != std::string::npos ) return "NG";
    return "--";
}

int FindModeIndexByKey( const std::vector<DynModeResult>& modes, const char* key )
{
    if ( !key ) return -1;
    for ( size_t i = 0; i < modes.size(); ++i )
    {
        if ( modes[i].key == key ) return static_cast<int>( i );
    }
    return -1;
}

std::vector<std::string> SplitPipe( const std::string& line )
{
    std::vector<std::string> out;
    size_t start = 0;
    while ( start <= line.size() )
    {
        const size_t p = line.find( '|', start );
        if ( p == std::string::npos )
        {
            out.push_back( line.substr( start ) );
            break;
        }
        out.push_back( line.substr( start, p - start ) );
        start = p + 1;
    }
    return out;
}

double SafeStod( const std::string& s, double def_v = 0.0 )
{
    if ( s.empty() ) return def_v;
    char* end = nullptr;
    const double v = std::strtod( s.c_str(), &end );
    return ( end == s.c_str() || !std::isfinite( v ) ) ? def_v : v;
}

} // namespace

// ---------------------------------------------------------------------------
// 4A. 时域响应曲线画布
// ---------------------------------------------------------------------------
class DynamicsCurveWidget : public Fl_Widget
{
public:
    DynamicsCurveWidget( int X, int Y, int W, int H ) : Fl_Widget( X, Y, W, H ) {}

    std::vector<DynSamplePoint> samples;
    bool longitudinal = true;
    bool free_modal = false;
    double alpha_trim = 3.0;
    double current_t = 0.0;
    double duration = 10.0;
    std::string subtitle;

    void draw() override
    {
        fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), fl_rgb_color( 250, 252, 255 ) );
        const int ix = x() + 2, iy = y() + 2, iw = w() - 4, ih = h() - 4;
        fl_push_clip( ix, iy, iw, ih );

        const int padL = 42, padR = 10, padT = 22, padB = 22;
        const int px0 = ix + padL;
        const int py0 = iy + padT;
        const int pw = std::max( 40, iw - padL - padR );
        const int ph = std::max( 40, ih - padT - padB );

        // 图例栏
        fl_font( FL_HELVETICA, 10 );
        int lx = ix + 6;
        auto draw_legend = [&]( const char* txt, Fl_Color col, bool dashed )
        {
            fl_color( col );
            fl_line_style( dashed ? FL_DASH : FL_SOLID, 2 );
            fl_line( lx, iy + 11, lx + 14, iy + 11 );
            fl_line_style( 0 );
            fl_color( fl_rgb_color( 30, 41, 59 ) );
            fl_draw( txt, lx + 17, iy + 14 );
            lx += static_cast<int>( fl_width( txt ) ) + 26;
        };
        if ( longitudinal )
        {
            draw_legend( "俯仰 θ(°)", fl_rgb_color( 29, 78, 216 ), false );
            draw_legend( "Δα(°)", fl_rgb_color( 234, 88, 12 ), true );
            if ( !free_modal ) draw_legend( "输入 u", fl_rgb_color( 100, 116, 139 ), true );
        }
        else
        {
            draw_legend( "滚转 φ(°)", fl_rgb_color( 234, 88, 12 ), false );
            draw_legend( "偏航 ψ(°)", fl_rgb_color( 13, 148, 136 ), false );
            draw_legend( "侧滑 β(°)", fl_rgb_color( 124, 58, 237 ), true );
            if ( !free_modal ) draw_legend( "输入 u", fl_rgb_color( 100, 116, 139 ), true );
        }

        // Y 范围自适应
        double ymin = -1.0, ymax = 1.0;
        for ( const auto& pt : samples )
        {
            if ( longitudinal )
            {
                const double da = pt.alpha_deg - alpha_trim;
                ymin = std::min( { ymin, pt.theta_deg, da, free_modal ? 0.0 : pt.input_val } );
                ymax = std::max( { ymax, pt.theta_deg, da, free_modal ? 0.0 : pt.input_val } );
            }
            else
            {
                ymin = std::min( { ymin, pt.phi_deg, pt.psi_deg, pt.beta_deg, free_modal ? 0.0 : pt.input_val } );
                ymax = std::max( { ymax, pt.phi_deg, pt.psi_deg, pt.beta_deg, free_modal ? 0.0 : pt.input_val } );
            }
        }
        const double span_y = std::max( 1.0, ymax - ymin );
        ymin -= 0.12 * span_y;
        ymax += 0.12 * span_y;
        const double tmax = std::max( 0.5, duration );

        auto sx = [&]( double t ) { return px0 + static_cast<int>( std::round( ( t / tmax ) * pw ) ); };
        auto sy = [&]( double v ) { return py0 + ph - static_cast<int>( std::round( ( ( v - ymin ) / ( ymax - ymin ) ) * ph ) ); };

        // 网格与坐标轴
        fl_color( fl_rgb_color( 226, 232, 240 ) );
        for ( int i = 0; i <= 4; ++i )
        {
            const int gy = py0 + ( ph * i ) / 4;
            fl_line( px0, gy, px0 + pw, gy );
            const double val = ymax - ( ymax - ymin ) * i / 4.0;
            const std::string lbl = Fmt( val, std::fabs( ymax - ymin ) < 6.0 ? 1 : 0 );
            fl_color( fl_rgb_color( 71, 85, 105 ) );
            fl_draw( lbl.c_str(), ix + 3, gy + 4 );
            fl_color( fl_rgb_color( 226, 232, 240 ) );
        }
        for ( int i = 0; i <= 5; ++i )
        {
            const int gx = px0 + ( pw * i ) / 5;
            fl_line( gx, py0, gx, py0 + ph );
            const double tv = tmax * i / 5.0;
            const std::string lbl = Fmt( tv, 1 ) + "s";
            const int lw = static_cast<int>( std::ceil( fl_width( lbl.c_str() ) ) );
            int tx = gx - lw / 2;
            if ( i == 0 ) tx = px0;
            else if ( i == 5 ) tx = px0 + pw - lw;
            fl_color( fl_rgb_color( 71, 85, 105 ) );
            fl_draw( lbl.c_str(), tx, py0 + ph + 14 );
            fl_color( fl_rgb_color( 226, 232, 240 ) );
        }
        // 零参考线
        if ( ymin < 0.0 && ymax > 0.0 )
        {
            fl_color( fl_rgb_color( 148, 163, 184 ) );
            fl_line( px0, sy( 0.0 ), px0 + pw, sy( 0.0 ) );
        }
        fl_color( fl_rgb_color( 148, 163, 184 ) );
        fl_rect( px0, py0, pw, ph );

        auto draw_series = [&]( auto getter, Fl_Color col, int width, int style )
        {
            if ( samples.size() < 2 ) return;
            fl_color( col );
            fl_line_style( style, width );
            fl_begin_line();
            for ( const auto& pt : samples )
            {
                fl_vertex( sx( pt.t ), sy( getter( pt ) ) );
            }
            fl_end_line();
            fl_line_style( 0 );
        };

        if ( !free_modal )
        {
            draw_series( []( const DynSamplePoint& p ) { return p.input_val; },
                         fl_rgb_color( 148, 163, 184 ), 1, FL_DOT );
        }
        if ( longitudinal )
        {
            draw_series( [&]( const DynSamplePoint& p ) { return p.alpha_deg - alpha_trim; },
                         fl_rgb_color( 234, 88, 12 ), 1, FL_DASH );
            draw_series( []( const DynSamplePoint& p ) { return p.theta_deg; },
                         fl_rgb_color( 29, 78, 216 ), 2, FL_SOLID );
        }
        else
        {
            draw_series( []( const DynSamplePoint& p ) { return p.beta_deg; },
                         fl_rgb_color( 124, 58, 237 ), 1, FL_DASH );
            draw_series( []( const DynSamplePoint& p ) { return p.psi_deg; },
                         fl_rgb_color( 13, 148, 136 ), 2, FL_SOLID );
            draw_series( []( const DynSamplePoint& p ) { return p.phi_deg; },
                         fl_rgb_color( 234, 88, 12 ), 2, FL_SOLID );
        }

        // 实时红竖线播放游标
        const int cx = sx( ClampD( current_t, 0.0, tmax ) );
        fl_color( fl_rgb_color( 220, 38, 38 ) );
        fl_line_style( FL_SOLID, 2 );
        fl_line( cx, py0, cx, py0 + ph );
        fl_line_style( 0 );

        fl_pop_clip();
    }
};

// ---------------------------------------------------------------------------
// 4B. 3D 飞行器姿态可视化 + s 平面特征根分布双模画布
// ---------------------------------------------------------------------------
class AircraftAttitudeWidget : public Fl_Widget
{
public:
    AircraftAttitudeWidget( int X, int Y, int W, int H ) : Fl_Widget( X, Y, W, H ) {}

    int view_mode = 0; // 0 = 3D volumetric attitude model, 1 = s-plane pole-zero plot
    AircraftSnapParams snap;
    double theta_deg = 0.0;
    double phi_deg = 0.0;
    double psi_deg = 0.0;
    double alpha_deg = 0.0;
    double beta_deg = 0.0;
    double elevator_deg = 0.0;
    double aileron_deg = 0.0;
    double rudder_deg = 0.0;
    double current_t = 0.0;
    std::string mode_badge;
    std::vector<DynModeResult> modes;

    // 交互相机参数（支持左键拖动轨道旋转、滚轮缩放、双击复位）
    double cam_yaw = -0.62;
    double cam_pitch = 0.40;
    double cam_zoom = 1.00;
    bool dragging = false;
    int last_mx = 0;
    int last_my = 0;
    std::unique_ptr<AaCanvas2x> m_Canvas;

    void ResetCamera()
    {
        cam_yaw = -0.62;
        cam_pitch = 0.40;
        cam_zoom = 1.00;
        redraw();
    }

    int handle( int event ) override
    {
        if ( view_mode != 0 )
        {
            return Fl_Widget::handle( event );
        }
        switch ( event )
        {
        case FL_ENTER:
        case FL_LEAVE:
            return 1;
        case FL_PUSH:
            if ( Fl::event_button() == FL_LEFT_MOUSE )
            {
                if ( Fl::event_clicks() > 0 )
                {
                    ResetCamera();
                    dragging = false;
                    return 1;
                }
                dragging = true;
                last_mx = Fl::event_x();
                last_my = Fl::event_y();
                return 1;
            }
            if ( Fl::event_button() == FL_RIGHT_MOUSE )
            {
                ResetCamera();
                return 1;
            }
            break;
        case FL_DRAG:
            if ( dragging )
            {
                const int mx = Fl::event_x();
                const int my = Fl::event_y();
                cam_yaw += ( mx - last_mx ) * 0.012;
                cam_pitch = ClampD( cam_pitch + ( my - last_my ) * 0.012, -1.45, 1.45 );
                last_mx = mx;
                last_my = my;
                redraw();
                return 1;
            }
            break;
        case FL_RELEASE:
            if ( dragging )
            {
                dragging = false;
                redraw();
                return 1;
            }
            break;
        case FL_MOUSEWHEEL:
            if ( Fl::event_inside( this ) )
            {
                const int dy = Fl::event_dy();
                if ( dy != 0 )
                {
                    cam_zoom = ClampD( cam_zoom * ( dy < 0 ? 1.10 : 0.91 ), 0.45, 2.40 );
                    redraw();
                    return 1;
                }
            }
            break;
        default:
            break;
        }
        return Fl_Widget::handle( event );
    }

    struct Vec3 { double x, y, z; };

    void draw() override
    {
        if ( view_mode == 1 )
        {
            DrawSPlane();
        }
        else
        {
            Draw3DAttitude();
        }
    }

private:
    void Draw3DAttitude()
    {
        fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), fl_rgb_color( 11, 17, 32 ) );
        const int ix = x() + 2, iy = y() + 2, iw = w() - 4, ih = h() - 4;
        if ( iw < 40 || ih < 40 ) return;
        fl_push_clip( ix, iy, iw, ih );

        const double th = ClampD( theta_deg, -65.0, 65.0 ) * kPi / 180.0;
        const double ph = ClampD( phi_deg, -75.0, 75.0 ) * kPi / 180.0;
        const double ps = ClampD( psi_deg, -75.0, 75.0 ) * kPi / 180.0;

        auto rot_body = [&]( Vec3 p ) -> Vec3
        {
            const double cph = std::cos( ph ), sph = std::sin( ph );
            Vec3 a{ p.x, p.y * cph - p.z * sph, p.y * sph + p.z * cph };
            const double cth = std::cos( -th ), sth = std::sin( -th );
            Vec3 b{ a.x * cth + a.z * sth, a.y, -a.x * sth + a.z * cth };
            const double cps = std::cos( -ps ), sps = std::sin( -ps );
            return Vec3{ b.x * cps - b.y * sps, b.x * sps + b.y * cps, b.z };
        };

        auto v_sub = []( Vec3 a, Vec3 b ) -> Vec3 { return { a.x - b.x, a.y - b.y, a.z - b.z }; };
        auto v_add = []( Vec3 a, Vec3 b ) -> Vec3 { return { a.x + b.x, a.y + b.y, a.z + b.z }; };
        auto v_mul = []( Vec3 a, double s ) -> Vec3 { return { a.x * s, a.y * s, a.z * s }; };
        auto v_dot = []( Vec3 a, Vec3 b ) -> double { return a.x * b.x + a.y * b.y + a.z * b.z; };
        auto v_cross = []( Vec3 a, Vec3 b ) -> Vec3
        {
            return { a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x };
        };
        auto v_norm = []( Vec3 a ) -> Vec3
        {
            const double l = std::sqrt( a.x * a.x + a.y * a.y + a.z * a.z );
            return ( l > 1e-9 ) ? Vec3{ a.x / l, a.y / l, a.z / l } : Vec3{ 0.0, 0.0, 1.0 };
        };

        const double cy = std::cos( cam_yaw ), sy = std::sin( cam_yaw );
        const double cp = std::cos( cam_pitch ), sp = std::sin( cam_pitch );
        const double scale = std::min( iw, ih ) * 0.40 * cam_zoom;
        const float cx = iw * 0.50f;
        const float cz = ih * 0.52f;

        auto project = [&]( Vec3 w_pt, double& depth_out ) -> Gdiplus::PointF
        {
            const double rx = w_pt.x * cy - w_pt.y * sy;
            const double ry = w_pt.x * sy + w_pt.y * cy;
            const double rz = w_pt.z;
            const double py_d = ry * cp - rz * sp;
            const double pz_u = ry * sp + rz * cp;
            const double persp = 3.4 / std::max( 1.2, 3.4 + py_d * 0.45 );
            depth_out = py_d;
            return Gdiplus::PointF(
                cx + static_cast<float>( rx * scale * persp ),
                cz - static_cast<float>( pz_u * scale * persp ) );
        };

        // 归一化机体几何参数（与正向设计参数严格同步）
        const bool is_fw = ( snap.config == "flying_wing" );
        const bool is_vtail = ( snap.config == "vtail" );
        const bool is_canard = ( snap.config == "canard" );
        const bool is_tandem = ( snap.config == "tandem" );
        const bool is_jet = ( snap.engine == "turbojet" );
        const bool has_bwb_pod = ( is_fw && !snap.fuselage_enabled );
        const bool has_body = snap.fuselage_enabled || has_bwb_pod;

        const double span_raw = std::max( 0.5, snap.span_m );
        const double c_mean_raw = std::max( 0.08, snap.chord_m );
        const double tr = ClampD( snap.taper, 0.22, 1.0 );
        const double cr_raw = 2.0 * c_mean_raw / ( 1.0 + tr );
        const double fuse_raw = is_fw
            ? ( snap.fuselage_enabled ? std::max( snap.fuse_len_m, cr_raw * 1.04 ) : cr_raw * 1.10 )
            : std::max( snap.fuse_len_m, cr_raw * 1.55 );
        const double norm = std::max( { span_raw, fuse_raw * 1.15, 1.0 } );

        const double hs = ClampD( 0.5 * span_raw / norm * 1.92, 0.44, 1.06 );
        const double cr = ClampD( cr_raw / norm * 1.92, 0.14, 0.58 );
        const double ct = cr * tr;
        const double L = ClampD( fuse_raw / norm * 1.92, is_fw ? cr * 1.04 : 0.48, 1.50 );
        const double R = is_fw && !snap.fuselage_enabled
            ? ClampD( 0.10 * hs, 0.042, 0.10 )
            : ClampD( 0.5 * std::max( 0.07, snap.fuse_dia_m ) / norm * 2.15, 0.055, 0.175 );
        const double sw_rad = snap.sweep_deg * kPi / 180.0;
        const double dih_rad = snap.dihedral_deg * kPi / 180.0;

        // 机体坐标：+X 机头向前，+Y 左翼，+Z 向上；CG 约位于原点 (0,0,0)
        double x_nose = 0.48 * L;
        double x_tail = -0.52 * L;
        double x_w = 0.14 * L;
        if ( is_fw )
        {
            if ( snap.fuselage_enabled )
            {
                const double excess = std::max( 0.0, L - cr );
                const double nose_over = 0.62 * excess;
                x_w = 0.36 * cr + 0.15 * excess;
                x_nose = x_w + nose_over;
                x_tail = x_nose - L;
            }
            else
            {
                x_w = 0.36 * cr;
                x_nose = x_w + 0.06 * cr;
                x_tail = x_w - 1.04 * cr;
            }
        }
        else if ( is_canard ) x_w = -0.06 * L;
        else if ( is_tandem ) x_w = 0.28 * L;
        const double body_len = x_nose - x_tail;

        auto wing_le_x = [&]( double xle0, double half_sp, double rc, double tc, double sw_r, double eta )
        {
            const double cl = rc + ( tc - rc ) * eta;
            const double x_qc = ( xle0 - 0.25 * rc ) - ( eta * half_sp ) * std::tan( sw_r );
            return x_qc + 0.25 * cl;
        };

        // 光照配置：主太阳平行光 + 天空/地面半球漫反射 + Blinn-Phong 镜面高光
        const Vec3 sun_dir = v_norm( { 0.42, -0.36, 0.83 } );
        const Vec3 view_dir = v_norm( { -sy * cp, -cy * cp, sp } );
        const Vec3 half_vec = v_norm( v_add( sun_dir, view_dir ) );

        struct Face3D
        {
            Gdiplus::PointF spts[4];
            int npts = 4;
            Gdiplus::Color fill;
            Gdiplus::Color edge;
            float edge_w = 0.55f;
            double depth = 0.0;
        };
        std::vector<Face3D> faces;
        faces.reserve( 460 );

        // 地面投影阴影多边形收集（投影至地平圆盘 z_floor）
        const double z_floor = -0.48;
        std::vector<std::vector<Vec3>> shadow_loops;

        auto shade_surface = [&]( Vec3 n_body, Vec3 hint_body,
                                  int br, int bg, int bb,
                                  double shininess, double spec_strength,
                                  uchar edge_alpha, float edge_w,
                                  Gdiplus::Color& out_fill, Gdiplus::Color& out_edge )
        {
            if ( v_dot( n_body, hint_body ) < 0.0 ) n_body = v_mul( n_body, -1.0 );
            const Vec3 nw = v_norm( rot_body( n_body ) );
            const double diff = std::max( 0.0, v_dot( nw, sun_dir ) );
            const double hemi = 0.5 + 0.5 * nw.z; // 天空顶光 vs 机腹暗调
            const double spec = ( shininess > 0.0 )
                ? std::pow( std::max( 0.0, v_dot( nw, half_vec ) ), shininess ) * spec_strength
                : 0.0;
            const double amb = 0.30 + 0.24 * hemi;
            const double lit = amb + 0.54 * diff;

            const int r = static_cast<int>( ClampD( std::round( br * lit + 255.0 * spec ), 0.0, 255.0 ) );
            const int g = static_cast<int>( ClampD( std::round( bg * lit + 250.0 * spec ), 0.0, 255.0 ) );
            const int b = static_cast<int>( ClampD( std::round( bb * lit + 255.0 * spec ), 0.0, 255.0 ) );
            out_fill = Gdiplus::Color( 255, static_cast<BYTE>( r ), static_cast<BYTE>( g ), static_cast<BYTE>( b ) );
            const int er = static_cast<int>( ClampD( r * 0.72 + 28.0, 0.0, 255.0 ) );
            const int eg = static_cast<int>( ClampD( g * 0.75 + 32.0, 0.0, 255.0 ) );
            const int eb = static_cast<int>( ClampD( b * 0.80 + 38.0, 0.0, 255.0 ) );
            out_edge = Gdiplus::Color( edge_alpha, static_cast<BYTE>( er ), static_cast<BYTE>( eg ), static_cast<BYTE>( eb ) );
            (void)edge_w;
        };

        auto push_quad = [&]( Vec3 b0, Vec3 b1, Vec3 b2, Vec3 b3, Vec3 hint_body,
                              int br, int bg, int bb,
                              double shininess = 18.0, double spec_str = 0.20,
                              uchar edge_a = 75, float edge_w = 0.55f )
        {
            Face3D f;
            f.npts = 4;
            f.edge_w = edge_w;
            const Vec3 n_raw = v_norm( v_cross( v_sub( b1, b0 ), v_sub( b3, b0 ) ) );
            shade_surface( n_raw, hint_body, br, bg, bb, shininess, spec_str, edge_a, edge_w, f.fill, f.edge );
            double d0 = 0.0, d1 = 0.0, d2 = 0.0, d3 = 0.0;
            f.spts[0] = project( rot_body( b0 ), d0 );
            f.spts[1] = project( rot_body( b1 ), d1 );
            f.spts[2] = project( rot_body( b2 ), d2 );
            f.spts[3] = project( rot_body( b3 ), d3 );
            f.depth = 0.25 * ( d0 + d1 + d2 + d3 );
            faces.push_back( f );
        };

        // =====================================================================
        // 1) 三维体积化流线型机身（14 轴向站位 × 12 周向面片 = 168 曲面网格 + 雷达罩 + 玻璃座舱盖）
        // =====================================================================
        if ( has_body )
        {
            static const double kUStations[14] = {
                0.00, 0.04, 0.09, 0.14, 0.20, 0.27, 0.34, 0.40, 0.50, 0.62, 0.74, 0.84, 0.93, 1.00
            };
            constexpr int NU = 14;
            constexpr int NC = 12;
            Vec3 ring[NU][NC];
            for ( int i = 0; i < NU; ++i )
            {
                const double u = kUStations[i];
                const double xb = x_nose - u * body_len;
                double hw = 0.0, zt = 0.0, zb = 0.0;
                EvalFuselageStation( u, R, is_jet, hw, zt, zb );
                if ( i == 0 ) { hw = 0.03 * R; zt = zb + 0.04 * R; }
                const double z_scale = has_bwb_pod ? 0.56 : 1.0;
                const double z_mid = 0.5 * ( zt + zb ) * z_scale;
                const double rz_up = std::max( 0.003, ( zt - 0.5 * ( zt + zb ) ) * z_scale );
                const double rz_dn = std::max( 0.003, ( 0.5 * ( zt + zb ) - zb ) * z_scale );
                const double ry = std::max( 0.003, hw );
                for ( int k = 0; k < NC; ++k )
                {
                    const double ang = 2.0 * kPi * k / NC; // 0 = 背脊 +Z, pi/2 = 左侧 +Y
                    const double ca = std::cos( ang ), sa = std::sin( ang );
                    const double rz = ( ca >= 0.0 ) ? rz_up : rz_dn;
                    ring[i][k] = { xb, ry * sa, z_mid + rz * ca };
                }
            }

            for ( int i = 0; i < NU - 1; ++i )
            {
                const double u_mid = 0.5 * ( kUStations[i] + kUStations[i + 1] );
                for ( int k = 0; k < NC; ++k )
                {
                    const int kn = ( k + 1 ) % NC;
                    const double ang_mid = 2.0 * kPi * ( k + 0.5 ) / NC;
                    const Vec3 hint = v_norm( { ( i == 0 ? 0.35 : 0.0 ), std::sin( ang_mid ), std::cos( ang_mid ) } );

                    const bool is_radome = ( u_mid < 0.085 ) && ( !is_fw || snap.fuselage_enabled );
                    const bool is_canopy = ( !is_fw || snap.fuselage_enabled )
                        && ( u_mid > 0.135 && u_mid < 0.385 )
                        && ( std::cos( ang_mid ) > 0.42 );
                    const bool is_belly = ( std::cos( ang_mid ) < -0.25 );

                    int cr_b = has_bwb_pod ? 52 : 245;
                    int cg_b = has_bwb_pod ? 168 : 208;
                    int cb_b = has_bwb_pod ? 232 : 115;
                    double shin = 20.0, s_str = 0.24;
                    uchar ea = 55;
                    if ( is_radome )
                    {
                        cr_b = 62; cg_b = 74; cb_b = 92;
                        shin = 28.0; s_str = 0.32;
                    }
                    else if ( is_canopy )
                    {
                        cr_b = 36; cg_b = 104; cb_b = 178;
                        shin = 42.0; s_str = 0.62; ea = 95;
                    }
                    else if ( is_belly )
                    {
                        cr_b = has_bwb_pod ? 28 : 202;
                        cg_b = has_bwb_pod ? 108 : 148;
                        cb_b = has_bwb_pod ? 172 : 58;
                        shin = 14.0; s_str = 0.14;
                    }
                    push_quad( ring[i][k], ring[i][kn], ring[i + 1][kn], ring[i + 1][k],
                               hint, cr_b, cg_b, cb_b, shin, s_str, ea, 0.45f );
                }
            }

            // 机身投影阴影轮廓
            std::vector<Vec3> f_sh;
            for ( int i = 0; i < NU; ++i ) f_sh.push_back( ring[i][3] );
            for ( int i = NU - 1; i >= 0; --i ) f_sh.push_back( ring[i][9] );
            shadow_loops.push_back( std::move( f_sh ) );
        }

        // =====================================================================
        // 2) 闭合三维 NACA 翼型升力面生成器（含上/下弧面、圆头前缘、翼尖端盖与三维偏转舵面）
        // =====================================================================
        auto add_airfoil_wing_3d = [&]( Vec3 root_le, Vec3 tip_le,
                                        double rc, double tc, double tc_ratio, double camber,
                                        Vec3 up_dir, Vec3 out_dir,
                                        int ur, int ug, int ub,
                                        int lr, int lg, int lb,
                                        double ctrl_e0, double ctrl_e1, double ctrl_defl_deg )
        {
            static const double kEtas[6] = { 0.00, 0.18, 0.50, 0.72, 0.92, 1.00 };
            static const double kUCh[5]  = { 0.00, 0.14, 0.42, 0.70, 1.00 };
            const Vec3 up_n = v_norm( up_dir );
            const Vec3 out_n = v_norm( out_dir );
            const double defl_rad = ClampD( ctrl_defl_deg, -30.0, 30.0 ) * kPi / 180.0;

            auto eval_pt = [&]( double eta, double uc, bool upper ) -> Vec3
            {
                const Vec3 le = v_add( root_le, v_mul( v_sub( tip_le, root_le ), eta ) );
                const double ch = rc + ( tc - rc ) * eta;
                const double yt = 5.0 * tc_ratio * (
                    0.2969 * std::sqrt( std::max( 0.0, uc ) )
                    - 0.1260 * uc - 0.3516 * uc * uc
                    + 0.2843 * uc * uc * uc - 0.1030 * uc * uc * uc * uc );
                const double yc = camber * 4.0 * uc * ( 1.0 - uc );
                double h_loc = ch * ( yc + ( upper ? yt : -yt ) );
                double dx_aft = uc * ch;

                if ( uc > 0.70 && eta >= ctrl_e0 - 1e-4 && eta <= ctrl_e1 + 1e-4 && std::fabs( defl_rad ) > 1e-4 )
                {
                    const double arm = ( uc - 0.70 ) * ch;
                    dx_aft = 0.70 * ch + arm * std::cos( defl_rad );
                    h_loc -= arm * std::sin( defl_rad );
                }
                return v_add( Vec3{ le.x - dx_aft, le.y, le.z }, v_mul( up_n, h_loc ) );
            };

            for ( int ie = 0; ie < 5; ++ie )
            {
                const double e0 = kEtas[ie], e1 = kEtas[ie + 1];
                const double em = 0.5 * ( e0 + e1 );
                const bool in_ctrl_span = ( em >= ctrl_e0 && em <= ctrl_e1 );

                for ( int ic = 0; ic < 4; ++ic )
                {
                    const double u0 = kUCh[ic], u1 = kUCh[ic + 1];
                    const bool is_ctrl_panel = in_ctrl_span && ( ic == 3 );
                    const bool active_defl = is_ctrl_panel && ( std::fabs( ctrl_defl_deg ) > 0.6 );

                    int cur_ur = ur, cur_ug = ug, cur_ub = ub;
                    int cur_lr = lr, cur_lg = lg, cur_lb = lb;
                    uchar ea = ( ic == 3 && in_ctrl_span ) ? 155 : 80;
                    float ew = ( ic == 3 && in_ctrl_span ) ? 0.85f : 0.50f;
                    if ( active_defl )
                    {
                        cur_ur = 251; cur_ug = 146; cur_ub = 60;
                        cur_lr = 217; cur_lg = 119; cur_lb = 24;
                        ea = 195; ew = 0.95f;
                    }
                    else if ( is_ctrl_panel )
                    {
                        cur_ur = std::min( 255, static_cast<int>( ur * 0.82 + 45 ) );
                        cur_ug = std::min( 255, static_cast<int>( ug * 0.90 + 25 ) );
                        cur_ub = std::min( 255, static_cast<int>( ub * 0.95 + 15 ) );
                    }

                    const Vec3 u00 = eval_pt( e0, u0, true );
                    const Vec3 u10 = eval_pt( e1, u0, true );
                    const Vec3 u11 = eval_pt( e1, u1, true );
                    const Vec3 u01 = eval_pt( e0, u1, true );
                    const Vec3 up_hint = ( ic == 0 ) ? v_norm( v_add( up_n, { 0.45, 0.0, 0.0 } ) ) : up_n;
                    push_quad( u00, u10, u11, u01, up_hint, cur_ur, cur_ug, cur_ub, 24.0, 0.28, ea, ew );

                    const Vec3 l00 = eval_pt( e0, u0, false );
                    const Vec3 l10 = eval_pt( e1, u0, false );
                    const Vec3 l11 = eval_pt( e1, u1, false );
                    const Vec3 l01 = eval_pt( e0, u1, false );
                    const Vec3 lo_hint = ( ic == 0 ) ? v_norm( v_add( v_mul( up_n, -1.0 ), { 0.45, 0.0, 0.0 } ) ) : v_mul( up_n, -1.0 );
                    push_quad( l00, l01, l11, l10, lo_hint, cur_lr, cur_lg, cur_lb, 14.0, 0.14, 65, 0.45f );
                }
            }

            // 闭合翼尖端盖
            for ( int ic = 0; ic < 4; ++ic )
            {
                const double u0 = kUCh[ic], u1 = kUCh[ic + 1];
                push_quad( eval_pt( 1.0, u0, true ), eval_pt( 1.0, u1, true ),
                           eval_pt( 1.0, u1, false ), eval_pt( 1.0, u0, false ),
                           out_n, lr, lg, lb, 16.0, 0.18, 110, 0.6f );
            }

            // 投射阴影轮廓
            shadow_loops.push_back( {
                root_le, tip_le,
                { tip_le.x - tc, tip_le.y, tip_le.z },
                { root_le.x - rc, root_le.y, root_le.z }
            } );
        };

        // 3) 主翼 + 翼梢小翼（翼根起于机身外缘，完全无多边形穿插）
        const double y_root_w = has_body && !is_fw ? std::min( 0.84 * R, 0.22 * hs ) : 0.0;
        const double eta_root = y_root_w / std::max( hs, 1e-6 );
        const double x_root_le = wing_le_x( x_w, hs, cr, ct, sw_rad, eta_root );
        const double x_tip_le  = wing_le_x( x_w, hs, cr, ct, sw_rad, 1.0 );
        const double c_root_eff = cr + ( ct - cr ) * eta_root;
        const double z_root_w = is_tandem ? -0.22 * R : ( has_body ? 0.06 * R : 0.0 );
        const double dz_wing = ( hs - y_root_w ) * std::tan( dih_rad );

        const bool has_wl = snap.winglet_enabled || is_fw;
        const double wl_h = has_wl ? ( 0.19 * hs * ClampD( snap.winglet_scale, 0.4, 2.0 ) ) : 0.0;
        const double wl_cant = 72.0 * kPi / 180.0;

        for ( double sgn : { -1.0, 1.0 } )
        {
            const Vec3 r_le{ x_root_le, sgn * y_root_w, z_root_w };
            const Vec3 t_le{ x_tip_le, sgn * hs, z_root_w + dz_wing };
            const Vec3 w_up{ 0.0, -sgn * std::sin( dih_rad ), std::cos( dih_rad ) };
            // 左副翼与右副翼差动偏转；飞翼升降副翼叠加俯仰与滚转
            const double defl_w = is_fw
                ? ( elevator_deg + sgn * aileron_deg )
                : ( sgn * aileron_deg );

            add_airfoil_wing_3d( r_le, t_le, c_root_eff, ct, 0.13, is_fw ? 0.010 : 0.022,
                                 w_up, { 0.0, sgn, 0.0 },
                                 56, 189, 248,   // 上翼面天空青蓝
                                 28, 118, 182,   // 下翼面深海蓝
                                 0.48, 0.93, defl_w );

            if ( has_wl && wl_h > 1e-4 )
            {
                const double dy_wl = wl_h * std::cos( wl_cant );
                const double dz_wl = wl_h * std::sin( wl_cant );
                const Vec3 wl_tip{ x_tip_le - 0.36 * ct, sgn * ( hs + dy_wl ), z_root_w + dz_wing + dz_wl };
                const Vec3 wl_up{ 0.0, -sgn * std::sin( wl_cant ), std::cos( wl_cant ) };
                add_airfoil_wing_3d( t_le, wl_tip, ct, 0.52 * ct, 0.10, 0.0,
                                     wl_up, { 0.0, sgn * 0.3, 1.0 },
                                     45, 212, 191, 20, 140, 128,
                                     2.0, 2.0, 0.0 );
            }
        }

        // 4) 平尾 / V尾 / 鸭翼 / 串列后翼 + 垂尾 / 双垂尾
        const double x_emp = x_tail + 0.14 * body_len;
        if ( snap.config == "conventional" )
        {
            const double vh_f = std::sqrt( ClampD( snap.vh / 0.55, 0.45, 1.85 ) );
            const double ths = hs * 0.36 * vh_f;
            const double tcr = cr * 0.54 * vh_f;
            const double tct = 0.55 * tcr;
            const double yr_t = has_body ? std::min( 0.42 * R, 0.25 * ths ) : 0.0;
            for ( double sgn : { -1.0, 1.0 } )
            {
                add_airfoil_wing_3d(
                    { x_emp + 0.35 * tcr, sgn * yr_t, 0.18 * R },
                    { x_emp + 0.05 * tcr, sgn * ths, 0.18 * R },
                    tcr, tct, 0.10, 0.0,
                    { 0.0, 0.0, 1.0 }, { 0.0, sgn, 0.0 },
                    74, 222, 128, 34, 150, 82,
                    0.16, 0.94, elevator_deg );
            }
            const double vv_f = std::sqrt( ClampD( snap.vv / 0.04, 0.45, 2.0 ) );
            const double v_hz = hs * ( snap.twin_vtail ? 0.23 : 0.29 ) * vv_f;
            const double vcr = cr * ( snap.twin_vtail ? 0.48 : 0.58 ) * vv_f;
            if ( snap.twin_vtail )
            {
                for ( double sgn : { -1.0, 1.0 } )
                {
                    add_airfoil_wing_3d(
                        { x_emp + 0.32 * vcr, sgn * ths, 0.18 * R },
                        { x_emp - 0.05 * vcr, sgn * ths, 0.18 * R + v_hz },
                        vcr, 0.54 * vcr, 0.10, 0.0,
                        { 0.0, 1.0, 0.0 }, { 0.0, 0.0, 1.0 },
                        192, 132, 252, 138, 82, 204,
                        0.16, 0.92, rudder_deg );
                }
            }
            else
            {
                add_airfoil_wing_3d(
                    { x_emp + 0.42 * vcr, 0.0, 0.32 * R },
                    { x_emp - 0.02 * vcr, 0.0, 0.32 * R + v_hz },
                    vcr, 0.50 * vcr, 0.10, 0.0,
                    { 0.0, 1.0, 0.0 }, { 0.0, 0.0, 1.0 },
                    251, 146, 60, 194, 92, 24,
                    0.16, 0.92, rudder_deg );
            }
        }
        else if ( is_vtail )
        {
            const double vtail_sgn = ( snap.tail_dihedral_deg < 0.0 ) ? -1.0 : 1.0;
            const double vt_ang = vtail_sgn * ClampD( std::fabs( snap.tail_dihedral_deg ), 20.0, 62.0 ) * kPi / 180.0;
            const double vlen = hs * 0.40 * std::sqrt( ClampD( snap.vh / 0.55, 0.5, 1.8 ) );
            const double vcr = cr * 0.56;
            const double yr_v = has_body ? 0.32 * R : 0.0;
            const double zr_v = ( vtail_sgn < 0.0 ) ? -0.20 * R : 0.22 * R;
            for ( double sgn : { -1.0, 1.0 } )
            {
                const Vec3 v_up{ 0.0, -sgn * std::sin( vt_ang ), std::cos( vt_ang ) };
                const double rv_defl = elevator_deg - vtail_sgn * sgn * 0.75 * rudder_deg;
                add_airfoil_wing_3d(
                    { x_emp + 0.38 * vcr, sgn * yr_v, zr_v },
                    { x_emp + 0.02 * vcr, sgn * ( yr_v + vlen * std::cos( vt_ang ) ), zr_v + vlen * std::sin( vt_ang ) },
                    vcr, 0.52 * vcr, 0.10, 0.0,
                    v_up, { 0.0, sgn * std::cos( vt_ang ), std::sin( vt_ang ) },
                    167, 139, 250, 118, 88, 208,
                    0.16, 0.94, rv_defl );
            }
        }
        else if ( is_canard )
        {
            const double cf = std::sqrt( ClampD( snap.canard_scale, 0.45, 1.9 ) );
            const double chs = hs * 0.42 * cf;
            const double ccr = cr * 0.50 * cf;
            const double xc = x_nose - 0.14 * body_len;
            const double yr_c = has_body ? std::min( 0.68 * R, 0.25 * chs ) : 0.0;
            for ( double sgn : { -1.0, 1.0 } )
            {
                // 鸭翼抬头时后缘向下偏转 (+)，产生正升力抬头力矩
                add_airfoil_wing_3d(
                    { xc, sgn * yr_c, 0.12 * R },
                    { xc - 0.18 * ccr, sgn * chs, 0.14 * R },
                    ccr, 0.56 * ccr, 0.11, 0.016,
                    { 0.0, 0.0, 1.0 }, { 0.0, sgn, 0.0 },
                    74, 222, 128, 34, 150, 82,
                    0.18, 0.94, -elevator_deg );
            }
            const double v_hz = hs * 0.27 * std::sqrt( ClampD( snap.vv / 0.04, 0.5, 1.9 ) );
            const double vcr = cr * 0.54;
            add_airfoil_wing_3d(
                { x_emp + 0.36 * vcr, 0.0, 0.28 * R },
                { x_emp - 0.04 * vcr, 0.0, 0.28 * R + v_hz },
                vcr, 0.50 * vcr, 0.10, 0.0,
                { 0.0, 1.0, 0.0 }, { 0.0, 0.0, 1.0 },
                251, 146, 60, 194, 92, 24,
                0.18, 0.92, rudder_deg );
        }
        else if ( is_tandem )
        {
            const double tf = std::sqrt( ClampD( snap.tandem_scale, 0.55, 1.55 ) );
            const double rhs = hs * 0.92 * tf;
            const double rcr = cr * 0.88 * tf;
            const double rct = rcr * tr;
            const double xr = x_tail + 0.30 * body_len;
            const double yr_r = has_body ? std::min( 0.62 * R, 0.18 * rhs ) : 0.0;
            const double xr_tip = wing_le_x( xr, rhs, rcr, rct, sw_rad, 1.0 );
            for ( double sgn : { -1.0, 1.0 } )
            {
                add_airfoil_wing_3d(
                    { xr, sgn * yr_r, 0.48 * R },
                    { xr_tip, sgn * rhs, 0.48 * R + ( rhs - yr_r ) * std::tan( dih_rad ) },
                    rcr, rct, 0.12, 0.018,
                    { 0.0, -sgn * std::sin( dih_rad ), std::cos( dih_rad ) }, { 0.0, sgn, 0.0 },
                    45, 212, 191, 20, 138, 126,
                    0.22, 0.92, elevator_deg );
            }
            const double v_hz = hs * 0.25;
            const double vcr = cr * 0.50;
            add_airfoil_wing_3d(
                { x_tail + 0.42 * vcr, 0.0, 0.42 * R },
                { x_tail, 0.0, 0.42 * R + v_hz },
                vcr, 0.50 * vcr, 0.10, 0.0,
                { 0.0, 1.0, 0.0 }, { 0.0, 0.0, 1.0 },
                251, 146, 60, 194, 92, 24,
                0.18, 0.92, rudder_deg );
        }
        else if ( is_fw && snap.fw_vtail_enabled )
        {
            const double v_hz = hs * 0.24;
            const double vcr = cr * 0.46;
            add_airfoil_wing_3d(
                { x_w - 0.44 * cr, 0.0, 0.18 * R },
                { x_w - 0.78 * cr, 0.0, 0.18 * R + v_hz },
                vcr, 0.48 * vcr, 0.10, 0.0,
                { 0.0, 1.0, 0.0 }, { 0.0, 0.0, 1.0 },
                251, 146, 60, 194, 92, 24,
                0.18, 0.92, rudder_deg );
        }

        // 5) 涡喷金属尾喷口（螺旋桨不在此气动机体预览中绘制）
        if ( is_jet )
        {
            // 金属尾喷管环 + 涡轮暖光内锥
            constexpr int NJ = 10;
            const double r_noz = 0.38 * R;
            const double z_noz = 0.22 * R;
            for ( int k = 0; k < NJ; ++k )
            {
                const double a0 = 2.0 * kPi * k / NJ;
                const double a1 = 2.0 * kPi * ( k + 1 ) / NJ;
                const Vec3 p0{ x_tail + 0.04 * L, r_noz * std::sin( a0 ), z_noz + r_noz * std::cos( a0 ) };
                const Vec3 p1{ x_tail + 0.04 * L, r_noz * std::sin( a1 ), z_noz + r_noz * std::cos( a1 ) };
                const Vec3 p2{ x_tail - 0.035 * L, 0.82 * r_noz * std::sin( a1 ), z_noz + 0.82 * r_noz * std::cos( a1 ) };
                const Vec3 p3{ x_tail - 0.035 * L, 0.82 * r_noz * std::sin( a0 ), z_noz + 0.82 * r_noz * std::cos( a0 ) };
                push_quad( p0, p1, p2, p3, { 0.0, std::sin( 0.5 * ( a0 + a1 ) ), std::cos( 0.5 * ( a0 + a1 ) ) },
                           82, 96, 117, 35.0, 0.45, 90, 0.5f );
                // 内喷口余辉端面
                const Vec3 c_in{ x_tail - 0.02 * L, 0.0, z_noz };
                push_quad( p3, p2, c_in, c_in, { -1.0, 0.0, 0.0 },
                           249, 115, 22, 10.0, 0.1, 40, 0.3f );
            }
        }

        // =====================================================================
        // GDI+ 2x 超采样离屏渲染：夜空视景渐变 + 罗盘网格 + 实时投影阴影 + 画家深度排序
        // =====================================================================
        if ( !m_Canvas || m_Canvas->lw != iw || m_Canvas->lh != ih )
        {
            m_Canvas = std::make_unique<AaCanvas2x>( iw, ih );
        }
        AaCanvas2x& cv = *m_Canvas;
        if ( cv.Valid() )
        {
            cv.FillVGrad( 0.0f, 0.0f, static_cast<float>( iw ), static_cast<float>( ih ),
                          Gdiplus::Color( 255, 10, 17, 34 ),
                          Gdiplus::Color( 255, 19, 32, 56 ) );

            // 背景微弱刻度格线
            for ( int gx = 32; gx < iw; gx += 32 )
                cv.Line( static_cast<float>( gx ), 0.0f, static_cast<float>( gx ), static_cast<float>( ih ),
                         Gdiplus::Color( 45, 51, 65, 85 ), 0.6f );
            for ( int gy = 32; gy < ih; gy += 32 )
                cv.Line( 0.0f, static_cast<float>( gy ), static_cast<float>( iw ), static_cast<float>( gy ),
                         Gdiplus::Color( 45, 51, 65, 85 ), 0.6f );

            // 1) 三维透视地平罗盘圆盘与十字基准线 (z = z_floor)
            const double r_ring = 1.05;
            for ( double rr : { 0.52, r_ring } )
            {
                std::vector<Gdiplus::PointF> ring_pts;
                ring_pts.reserve( 48 );
                for ( int k = 0; k < 48; ++k )
                {
                    const double a = 2.0 * kPi * k / 48.0;
                    double d = 0.0;
                    ring_pts.push_back( project( { rr * std::cos( a ), rr * std::sin( a ), z_floor }, d ) );
                }
                cv.Polyline( ring_pts,
                             rr > 0.8 ? Gdiplus::Color( 150, 71, 85, 105 ) : Gdiplus::Color( 85, 51, 65, 85 ),
                             rr > 0.8 ? 1.1f : 0.75f, true, rr < 0.8 );
            }
            for ( int deg = 0; deg < 360; deg += 30 )
            {
                const double a = deg * kPi / 180.0;
                const double r_in = ( deg % 90 == 0 ) ? 0.0 : ( r_ring - 0.08 );
                double d0 = 0.0, d1 = 0.0;
                const auto p0 = project( { r_in * std::cos( a ), r_in * std::sin( a ), z_floor }, d0 );
                const auto p1 = project( { r_ring * std::cos( a ), r_ring * std::sin( a ), z_floor }, d1 );
                cv.Line( p0.X, p0.Y, p1.X, p1.Y,
                         ( deg == 0 ) ? Gdiplus::Color( 180, 248, 113, 113 ) : Gdiplus::Color( 95, 71, 85, 105 ),
                         ( deg % 90 == 0 ) ? 0.9f : 0.7f );
            }

            // 2) 实时姿态地面投影阴影（清晰映射俯仰/滚转/偏航空间姿态角）
            for ( const auto& loop : shadow_loops )
            {
                std::vector<Gdiplus::PointF> spts;
                spts.reserve( loop.size() );
                for ( const auto& bp : loop )
                {
                    const Vec3 wp = rot_body( bp );
                    double d = 0.0;
                    spts.push_back( project( { wp.x, wp.y, z_floor }, d ) );
                }
                cv.Poly( spts, Gdiplus::Color( 105, 3, 7, 18 ), Gdiplus::Color( 0, 0, 0, 0 ), 0.0f );
            }
            // CG 到地面投影垂线
            {
                double d0 = 0.0, d1 = 0.0;
                const auto pcg = project( { 0.0, 0.0, 0.0 }, d0 );
                const auto psh = project( { 0.0, 0.0, z_floor }, d1 );
                cv.Line( pcg.X, pcg.Y, psh.X, psh.Y, Gdiplus::Color( 120, 100, 116, 139 ), 0.85f, true, 3.0f, 2.5f );
                cv.Circle( psh.X, psh.Y, 2.4f, Gdiplus::Color( 170, 56, 189, 248 ) );
            }

            // 3) 画家算法由远及近绘制三维曲面网格
            std::sort( faces.begin(), faces.end(),
                       []( const Face3D& a, const Face3D& b ) { return a.depth > b.depth; } );
            // 注意：project 中 depth_out = py_d 为离相机距离（越大越远），先画大 py_d（远处），后画小 py_d（近处）！
            for ( const auto& f : faces )
            {
                cv.PolyRaw( f.spts, f.npts, f.fill, f.edge, f.edge_w );
            }

            // 4) 机体坐标轴箭头 (Xb / Yb / Zb) + 来流相对风速矢量 V∞ (反映 α/β)
            auto draw_arrow_3d = [&]( Vec3 b_from, Vec3 b_to, Gdiplus::Color col, float w_px )
            {
                double d0 = 0.0, d1 = 0.0;
                const auto p0 = project( rot_body( b_from ), d0 );
                const auto p1 = project( rot_body( b_to ), d1 );
                cv.Line( p0.X, p0.Y, p1.X, p1.Y, col, w_px );
                const float dx = p1.X - p0.X, dy = p1.Y - p0.Y;
                const float len = std::sqrt( dx * dx + dy * dy );
                if ( len > 6.0f )
                {
                    const float ux = dx / len, uy = dy / len;
                    const float hl = 6.0f, hw = 2.8f;
                    std::vector<Gdiplus::PointF> ah = {
                        p1,
                        { p1.X - hl * ux + hw * uy, p1.Y - hl * uy - hw * ux },
                        { p1.X - hl * ux - hw * uy, p1.Y - hl * uy + hw * ux }
                    };
                    cv.Poly( ah, col, col, 0.5f );
                }
            };
            draw_arrow_3d( { 0.0, 0.0, 0.0 }, { std::max( 0.88, x_nose + 0.24 ), 0.0, 0.0 }, Gdiplus::Color( 235, 248, 113, 113 ), 1.6f );
            draw_arrow_3d( { 0.0, 0.0, 0.0 }, { 0.0, std::max( 0.80, hs + 0.14 ), 0.0 }, Gdiplus::Color( 235, 74, 222, 128 ), 1.5f );
            draw_arrow_3d( { 0.0, 0.0, 0.0 }, { 0.0, 0.0, 0.62 }, Gdiplus::Color( 235, 96, 165, 250 ), 1.5f );

            // 来流矢量箭头（机头前方显示迎角 α 与侧滑角 β）
            {
                const double al = ClampD( alpha_deg, -35.0, 35.0 ) * kPi / 180.0;
                const double be = ClampD( beta_deg, -35.0, 35.0 ) * kPi / 180.0;
                const Vec3 wind_dir_b{ -std::cos( al ) * std::cos( be ), std::sin( be ), std::sin( al ) * std::cos( be ) };
                const Vec3 tip_b{ x_nose + 0.08, 0.0, 0.0 };
                const Vec3 src_b = v_sub( tip_b, v_mul( wind_dir_b, 0.36 ) );
                draw_arrow_3d( src_b, tip_b, Gdiplus::Color( 220, 56, 189, 248 ), 1.4f );
            }

            // 6) 右上角迷你姿态球（人工地平仪：实时倾斜滚转 φ 与俯仰 θ）
            {
                const float r_hud = 17.0f;
                const float hx = static_cast<float>( iw ) - r_hud - 10.0f;
                const float hy = 38.0f;
                cv.Circle( hx, hy, r_hud, Gdiplus::Color( 210, 15, 23, 42 ),
                           Gdiplus::Color( 210, 100, 116, 139 ), 1.1f );
                const float pitch_off = static_cast<float>( ClampD( theta_deg, -35.0, 35.0 ) / 35.0 ) * ( r_hud * 0.55f );
                const float c_r = static_cast<float>( std::cos( -ph ) ), s_r = static_cast<float>( std::sin( -ph ) );
                const float lx = r_hud * 0.78f;
                cv.Line( hx - lx * c_r - pitch_off * s_r, hy - lx * s_r + pitch_off * c_r,
                         hx + lx * c_r - pitch_off * s_r, hy + lx * s_r + pitch_off * c_r,
                         Gdiplus::Color( 230, 56, 189, 248 ), 1.3f );
                // 固定机翼准星
                cv.Line( hx - 7.0f, hy, hx - 2.5f, hy, Gdiplus::Color( 245, 251, 191, 36 ), 1.5f );
                cv.Line( hx + 2.5f, hy, hx + 7.0f, hy, Gdiplus::Color( 245, 251, 191, 36 ), 1.5f );
                cv.Circle( hx, hy, 1.3f, Gdiplus::Color( 245, 251, 191, 36 ) );
            }

            cv.BlitHiDpiToFltk( ix, iy );
        }

        // 坐标轴文字标注
        auto draw_axis_lbl = [&]( Vec3 tip, Fl_Color col, const char* lbl )
        {
            double d = 0.0;
            const auto p1 = project( rot_body( tip ), d );
            fl_color( col );
            fl_font( FL_HELVETICA_BOLD, 10 );
            fl_draw( lbl, ix + static_cast<int>( std::round( p1.X ) ) + 3,
                     iy + static_cast<int>( std::round( p1.Y ) ) + 3 );
        };
        draw_axis_lbl( { std::max( 0.88, x_nose + 0.24 ), 0.0, 0.0 }, fl_rgb_color( 248, 113, 113 ), "Xb" );
        draw_axis_lbl( { 0.0, std::max( 0.80, hs + 0.14 ), 0.0 }, fl_rgb_color( 74, 222, 128 ), "Yb" );
        draw_axis_lbl( { 0.0, 0.0, 0.62 }, fl_rgb_color( 96, 165, 250 ), "Zb" );

        // 顶部与底部 HUD 叠加
        fl_font( FL_HELVETICA_BOLD, 11 );
        fl_color( fl_rgb_color( 241, 245, 249 ) );
        const std::string hud1 = "3D 姿态仿真  t=" + Fmt( current_t, 2 ) + "s";
        fl_draw( hud1.c_str(), ix + 8, iy + 15 );
        fl_font( FL_HELVETICA, 10 );
        fl_color( fl_rgb_color( 148, 163, 184 ) );
        if ( !mode_badge.empty() ) fl_draw( mode_badge.c_str(), ix + 8, iy + 29 );

        const double yaw_deg = std::fmod( cam_yaw * 180.0 / kPi + 540.0, 360.0 ) - 180.0;
        const double pit_deg = cam_pitch * 180.0 / kPi;
        const std::string cam_hud = "视角 " + Fmt( yaw_deg, 0 ) + "°/" + Fmt( pit_deg, 0 ) + "° " + Fmt( cam_zoom, 1 ) + "×";
        fl_draw( cam_hud.c_str(), ix + iw - static_cast<int>( fl_width( cam_hud.c_str() ) ) - 8, iy + 14 );

        std::string hud2 = "θ=" + Fmt( theta_deg, 1 ) + "°  φ=" + Fmt( phi_deg, 1 ) + "°  ψ=" + Fmt( psi_deg, 1 )
                         + "°   α=" + Fmt( alpha_deg, 1 ) + "°  β=" + Fmt( beta_deg, 1 ) + "°";
        if ( fl_width( hud2.c_str() ) > iw - 14 )
        {
            hud2 = "θ=" + Fmt( theta_deg, 1 ) + "° φ=" + Fmt( phi_deg, 1 ) + "° ψ=" + Fmt( psi_deg, 1 )
                 + "° α=" + Fmt( alpha_deg, 1 ) + "° β=" + Fmt( beta_deg, 1 ) + "°";
        }
        fl_color( fl_rgb_color( 125, 211, 252 ) );
        fl_draw( hud2.c_str(), ix + 8, iy + ih - 19 );
        fl_color( fl_rgb_color( 148, 163, 184 ) );
        const char* hint_full = "左键拖动旋转 · 滚轮缩放 · 双击复位 · 橙色高亮=偏转舵面";
        const char* hint_mid  = "左键旋转 · 滚轮缩放 · 双击复位 · 橙色=偏转舵面";
        const char* hint_min  = "左键旋转 · 滚轮缩放 · 双击复位";
        const char* hint_use  = ( fl_width( hint_full ) <= iw - 14 ) ? hint_full
                              : ( fl_width( hint_mid )  <= iw - 14 ) ? hint_mid : hint_min;
        fl_draw( hint_use, ix + 8, iy + ih - 6 );

        fl_pop_clip();
    }

    void DrawSPlane()
    {
        fl_draw_box( FL_DOWN_BOX, x(), y(), w(), h(), fl_rgb_color( 248, 250, 252 ) );
        const int ix = x() + 2, iy = y() + 2, iw = w() - 4, ih = h() - 4;
        fl_push_clip( ix, iy, iw, ih );

        const int padL = 36, padR = 10, padT = 22, padB = 38;
        const int px0 = ix + padL, py0 = iy + padT;
        const int pw = std::max( 40, iw - padL - padR );
        const int ph = std::max( 40, ih - padT - padB );

        double max_re = 2.0, max_im = 2.5, pos_re = 0.6;
        for ( const auto& m : modes )
        {
            if ( m.sigma < 0.0 ) max_re = std::max( max_re, std::fabs( m.sigma ) * 1.25 );
            else pos_re = std::max( pos_re, m.sigma * 1.4 + 0.5 );
            max_im = std::max( max_im, std::fabs( m.omega_d ) * 1.25 );
        }
        const double xmin = -max_re, xmax = std::max( pos_re, 0.22 * max_re );
        const double ymin = -max_im, ymax = max_im;

        auto sx = [&]( double re ) { return px0 + static_cast<int>( std::round( ( re - xmin ) / ( xmax - xmin ) * pw ) ); };
        auto sy = [&]( double im ) { return py0 + ph - static_cast<int>( std::round( ( im - ymin ) / ( ymax - ymin ) * ph ) ); };

        const int x_zero = sx( 0.0 );
        const int y_zero = sy( 0.0 );

        // 左右半平面稳定/发散底色
        fl_color( fl_rgb_color( 236, 253, 245 ) );
        fl_rectf( px0, py0, std::max( 0, x_zero - px0 ), ph );
        fl_color( fl_rgb_color( 254, 242, 242 ) );
        fl_rectf( x_zero, py0, std::max( 0, px0 + pw - x_zero ), ph );

        // 恒阻尼比射线 ζ = 0.2, 0.5, 0.7
        fl_color( fl_rgb_color( 203, 213, 225 ) );
        fl_line_style( FL_DOT, 1 );
        const double rlim = std::max( max_re, max_im ) * 1.4;
        for ( double zr : { 0.2, 0.5, 0.7 } )
        {
            const double ang = std::acos( zr );
            const double xr = -rlim * std::cos( ang );
            const double yr = rlim * std::sin( ang );
            fl_line( x_zero, y_zero, sx( xr ), sy( yr ) );
            fl_line( x_zero, y_zero, sx( xr ), sy( -yr ) );
        }
        fl_line_style( 0 );

        // 实轴与虚轴
        fl_color( fl_rgb_color( 100, 116, 139 ) );
        fl_line( px0, y_zero, px0 + pw, y_zero );
        fl_color( fl_rgb_color( 51, 65, 85 ) );
        fl_line_style( FL_SOLID, 2 );
        fl_line( x_zero, py0, x_zero, py0 + ph );
        fl_line_style( 0 );
        fl_color( fl_rgb_color( 148, 163, 184 ) );
        fl_rect( px0, py0, pw, ph );

        // 标题与坐标轴标注
        fl_font( FL_HELVETICA_BOLD, 11 );
        fl_color( fl_rgb_color( 15, 23, 42 ) );
        fl_draw( "s 平面特征根分布（左稳定 / 右发散）", ix + 8, iy + 15 );
        fl_font( FL_HELVETICA, 9 );
        fl_color( fl_rgb_color( 71, 85, 105 ) );
        fl_draw( Fmt( xmin, 1 ).c_str(), px0, py0 + ph + 12 );
        fl_draw( "0", x_zero - 3, py0 + ph + 12 );
        fl_draw( "Re(λ)", px0 + pw - 28, py0 + ph + 12 );
        fl_draw( Fmt( ymax, 1 ).c_str(), ix + 4, py0 + 10 );
        fl_draw( Fmt( ymin, 1 ).c_str(), ix + 4, py0 + ph );

        // 五大模态特征根 '×' 标记
        static const Fl_Color kModeCols[5] = {
            fl_rgb_color( 29, 78, 216 ),   // short_period
            fl_rgb_color( 14, 165, 233 ),  // phugoid
            fl_rgb_color( 21, 128, 61 ),   // roll
            fl_rgb_color( 147, 51, 234 ),  // spiral
            fl_rgb_color( 220, 38, 38 )    // dutch_roll
        };
        static const char* kShortTags[5] = { "SP", "PH", "Roll", "Sp", "DR" };

        auto draw_cross = []( int cx_p, int cy_p, Fl_Color col )
        {
            fl_color( col );
            fl_line_style( FL_SOLID, 2 );
            fl_line( cx_p - 4, cy_p - 4, cx_p + 4, cy_p + 4 );
            fl_line( cx_p - 4, cy_p + 4, cx_p + 4, cy_p - 4 );
            fl_line_style( 0 );
        };

        for ( size_t i = 0; i < modes.size(); ++i )
        {
            const auto& m = modes[i];
            int slot = -1;
            for ( int k = 0; k < 5; ++k )
            {
                if ( m.key == kDynModeKeys[k] ) { slot = k; break; }
            }
            if ( slot < 0 ) continue;
            const Fl_Color col = kModeCols[slot];
            const int px_m = static_cast<int>( ClampD( static_cast<double>( sx( m.sigma ) ), static_cast<double>( px0 + 4 ), static_cast<double>( px0 + pw - 4 ) ) );
            if ( !m.first_order && m.omega_d > 1e-4 )
            {
                const int py_pos = static_cast<int>( ClampD( static_cast<double>( sy( m.omega_d ) ), static_cast<double>( py0 + 6 ), static_cast<double>( py0 + ph - 6 ) ) );
                const int py_neg = static_cast<int>( ClampD( static_cast<double>( sy( -m.omega_d ) ), static_cast<double>( py0 + 6 ), static_cast<double>( py0 + ph - 6 ) ) );
                draw_cross( px_m, py_pos, col );
                draw_cross( px_m, py_neg, col );
                fl_font( FL_HELVETICA_BOLD, 9 );
                fl_color( col );
                fl_draw( kShortTags[slot], px_m + 6, py_pos + 3 );
            }
            else
            {
                const int py_r = y_zero;
                draw_cross( px_m, py_r, col );
                fl_font( FL_HELVETICA_BOLD, 9 );
                fl_color( col );
                fl_draw( kShortTags[slot], px_m - 6, py_r - ( slot == 2 ? 7 : -13 ) );
            }
        }

        // 底部紧凑图例
        fl_font( FL_HELVETICA, 9 );
        int lx = ix + 8;
        const int ly = iy + ih - 8;
        const char* kLeg[5] = { "SP短周期", "PH长周期", "Roll滚转", "Sp螺旋", "DR荷兰滚" };
        for ( int i = 0; i < 5; ++i )
        {
            fl_color( kModeCols[i] );
            fl_draw( kLeg[i], lx, ly );
            lx += static_cast<int>( fl_width( kLeg[i] ) ) + 9;
        }
        fl_pop_clip();
    }
};

// ===========================================================================
// AircraftDynamicsPanel 实现
// ===========================================================================
AircraftDynamicsPanel::AircraftDynamicsPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs )
    : Fl_Group( X, Y, W, H ), m_Cbs( std::move( cbs ) )
{
    BuildUI();
    end();
    RunFastCompute();
}

AircraftDynamicsPanel::~AircraftDynamicsPanel()
{
    StopAnimation();
}

void AircraftDynamicsPanel::BuildUI()
{
    const int X = x(), Y = y(), W = w(), H = h();
    const int LX = X + 6, LW = 286;
    const int MX = X + 298, MW = 412;
    const int RX = X + 716, RW = W - 722;

    // ---- 左列：工况控制与操作按钮 ----
    Fl_Box* l_title = new Fl_Box( LX, Y + 4, LW, 18, "动稳定性与受迫扰动设置" );
    l_title->labelfont( FL_HELVETICA_BOLD );
    l_title->labelsize( 12 );
    l_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    int ry = Y + 26;
    MakeLabel( LX, ry, 62, 23, "分析模式:" );
    m_ModeChoice = new Fl_Choice( LX + 66, ry, 218, 23 );
    m_ModeChoice->textsize( 11 );
    m_ModeChoice->add( "受迫扰动响应（脉冲·阵风）" );
    m_ModeChoice->add( "自由模态演示（5 大特征模态）" );
    m_ModeChoice->value( 0 );
    m_ModeChoice->callback( ChangedCB, this );

    ry += 28;
    MakeLabel( LX, ry, 62, 23, "扰动类型:" );
    m_DistTypeChoice = new Fl_Choice( LX + 66, ry, 218, 23 );
    m_DistTypeChoice->textsize( 11 );
    for ( int i = 0; i < 5; ++i ) m_DistTypeChoice->add( kDynDistLabels[i] );
    m_DistTypeChoice->value( 0 );
    m_DistTypeChoice->callback( ChangedCB, this );

    ry += 28;
    MakeLabel( LX, ry, 36, 22, "幅值:" );
    m_DistAmpInput = new Fl_Float_Input( LX + 38, ry, 48, 22 );
    m_DistAmpInput->value( "5.0" );
    m_DistAmpInput->textsize( 11 );
    m_DistAmpInput->when( FL_WHEN_RELEASE );
    m_DistAmpInput->callback( ChangedCB, this );

    MakeLabel( LX + 90, ry, 52, 22, "脉宽(s):" );
    m_DistWidthInput = new Fl_Float_Input( LX + 144, ry, 44, 22 );
    m_DistWidthInput->value( "0.35" );
    m_DistWidthInput->textsize( 11 );
    m_DistWidthInput->when( FL_WHEN_RELEASE );
    m_DistWidthInput->callback( ChangedCB, this );

    MakeLabel( LX + 190, ry, 50, 22, "时长(s):" );
    m_DistSimInput = new Fl_Float_Input( LX + 242, ry, 42, 22 );
    m_DistSimInput->value( "10.0" );
    m_DistSimInput->textsize( 11 );
    m_DistSimInput->when( FL_WHEN_RELEASE );
    m_DistSimInput->callback( ChangedCB, this );

    ry += 28;
    MakeLabel( LX, ry, 62, 23, "演示模态:" );
    m_ModalChoice = new Fl_Choice( LX + 66, ry, 218, 23 );
    m_ModalChoice->textsize( 11 );
    for ( int i = 0; i < 5; ++i ) m_ModalChoice->add( kDynModeChoiceLabels[i] );
    m_ModalChoice->value( 0 );
    m_ModalChoice->callback( ChangedCB, this );

    ry += 28;
    MakeLabel( LX, ry, 76, 22, "演示幅值(°):" );
    m_ModalAmpInput = new Fl_Float_Input( LX + 78, ry, 52, 22 );
    m_ModalAmpInput->value( "18.0" );
    m_ModalAmpInput->textsize( 11 );
    m_ModalAmpInput->when( FL_WHEN_RELEASE );
    m_ModalAmpInput->callback( ChangedCB, this );

    MakeLabel( LX + 136, ry, 38, 22, "倍速:" );
    m_SpeedChoice = new Fl_Choice( LX + 176, ry, 108, 22 );
    m_SpeedChoice->textsize( 11 );
    m_SpeedChoice->add( "0.5× 慢放" );
    m_SpeedChoice->add( "1.0× 常速" );
    m_SpeedChoice->add( "2.0× 快放" );
    m_SpeedChoice->value( 1 );

    ry += 27;
    m_ManualInertiaCheck = new Fl_Check_Button( LX, ry, 284, 22, "手动覆盖三轴转动惯量 (kg·m²)" );
    m_ManualInertiaCheck->labelsize( 11 );
    m_ManualInertiaCheck->value( 0 );
    m_ManualInertiaCheck->callback( ChangedCB, this );

    ry += 24;
    MakeLabel( LX, ry, 22, 22, "Ix:" );
    m_IxInput = new Fl_Float_Input( LX + 24, ry, 66, 22 ); m_IxInput->value( "16.4" ); m_IxInput->textsize( 11 );
    m_IxInput->callback( ChangedCB, this );
    MakeLabel( LX + 94, ry, 22, 22, "Iy:" );
    m_IyInput = new Fl_Float_Input( LX + 118, ry, 66, 22 ); m_IyInput->value( "7.8" ); m_IyInput->textsize( 11 );
    m_IyInput->callback( ChangedCB, this );
    MakeLabel( LX + 188, ry, 22, 22, "Iz:" );
    m_IzInput = new Fl_Float_Input( LX + 212, ry, 72, 22 ); m_IzInput->value( "24.5" ); m_IzInput->textsize( 11 );
    m_IzInput->callback( ChangedCB, this );

    ry += 30;
    m_FastRefreshBtn = new Fl_Button( LX, ry, 138, 28, "刷新快速估算" );
    m_FastRefreshBtn->labelsize( 11 );
    m_FastRefreshBtn->callback( FastRefreshCB, this );
    m_FastRefreshBtn->tooltip( "按当前正向设计几何与工况毫秒级刷新 5 模态与受迫响应" );

    m_HfSolveBtn = new Fl_Button( LX + 144, ry, 140, 28, "VSPAERO高保真求解" );
    m_HfSolveBtn->labelsize( 11 );
    m_HfSolveBtn->labelfont( FL_HELVETICA_BOLD );
    m_HfSolveBtn->color( fl_rgb_color( 219, 234, 254 ) );
    m_HfSolveBtn->callback( HfSolveCB, this );
    m_HfSolveBtn->tooltip( "运行真实 OpenVSP + VSPAERO -stab 求解稳定性导数，自动回填 5 模态、s 平面与 Word 报告" );

    ry += 33;
    m_ExportCsvBtn = new Fl_Button( LX, ry, 138, 24, "导出响应 CSV…" );
    m_ExportCsvBtn->labelsize( 11 );
    m_ExportCsvBtn->callback( ExportCsvCB, this );

    m_ExportMdBtn = new Fl_Button( LX + 144, ry, 140, 24, "导出动稳报告 MD…" );
    m_ExportMdBtn->labelsize( 11 );
    m_ExportMdBtn->callback( ExportMdCB, this );

    ry += 29;
    m_InfoBox = new Fl_Multiline_Output( LX, ry, 284, H - ( ry - Y ) - 6 );
    m_InfoBox->textfont( FL_COURIER );
    m_InfoBox->textsize( 10 );
    m_InfoBox->color( fl_rgb_color( 248, 250, 252 ) );

    // ---- 中列：五大模态表 + 时域响应曲线 ----
    Fl_Box* m_title = new Fl_Box( MX, Y + 4, MW, 18, "五大动稳定性模态与 MIL-F-8785C 品质（点击行切换演示模态）" );
    m_title->labelfont( FL_HELVETICA_BOLD );
    m_title->labelsize( 12 );
    m_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    m_ModesBrowser = new Fl_Hold_Browser( MX, Y + 24, MW, 136 );
    m_ModesBrowser->textfont( FL_COURIER );
    m_ModesBrowser->textsize( 11 );
    m_ModesBrowser->color( fl_rgb_color( 252, 253, 255 ) );
    static const int kModesColWidths[] = { 62, 76, 48, 44, 66, 0 };
    m_ModesBrowser->column_widths( kModesColWidths );
    m_ModesBrowser->column_char( '\t' );
    m_ModesBrowser->callback( ModeBrowserCB, this );

    Fl_Box* c_title = new Fl_Box( MX, Y + 166, MW, 18, "时域响应曲线（红竖线 = 当前播放时刻）" );
    c_title->labelfont( FL_HELVETICA_BOLD );
    c_title->labelsize( 12 );
    c_title->align( FL_ALIGN_LEFT | FL_ALIGN_INSIDE );

    m_CurveWidget = new DynamicsCurveWidget( MX, Y + 186, MW, H - 192 );

    // ---- 右列：3D 姿态 / s 平面图 + 播放条 + 实时遥测 ----
    m_View3DBtn = new Fl_Button( RX, Y + 4, 150, 22, "3D 姿态动画" );
    m_View3DBtn->labelsize( 11 );
    m_View3DBtn->labelfont( FL_HELVETICA_BOLD );
    m_View3DBtn->color( fl_rgb_color( 219, 234, 254 ) );
    m_View3DBtn->callback( View3DCB, this );

    m_ViewSPlaneBtn = new Fl_Button( RX + 154, Y + 4, RW - 154, 22, "s 平面特征根图" );
    m_ViewSPlaneBtn->labelsize( 11 );
    m_ViewSPlaneBtn->callback( ViewSPlaneCB, this );

    m_VisualWidget = new AircraftAttitudeWidget( RX, Y + 30, RW, 290 );

    m_PlayBtn = new Fl_Button( RX, Y + 324, 68, 24, "▶ 播放" );
    m_PlayBtn->labelsize( 11 );
    m_PlayBtn->labelfont( FL_HELVETICA_BOLD );
    m_PlayBtn->callback( PlayCB, this );

    m_ResetBtn = new Fl_Button( RX + 72, Y + 324, 56, 24, "↺ 重置" );
    m_ResetBtn->labelsize( 11 );
    m_ResetBtn->callback( ResetCB, this );

    m_TimeSlider = new Fl_Hor_Value_Slider( RX + 132, Y + 324, RW - 132, 24 );
    m_TimeSlider->bounds( 0.0, 10.0 );
    m_TimeSlider->step( 0.02 );
    m_TimeSlider->value( 0.0 );
    m_TimeSlider->textsize( 10 );
    m_TimeSlider->when( FL_WHEN_CHANGED );
    m_TimeSlider->callback( TimeSliderCB, this );

    m_AttitudeReadout = new Fl_Multiline_Output( RX, Y + 352, RW, H - 358 );
    m_AttitudeReadout->textfont( FL_COURIER );
    m_AttitudeReadout->textsize( 11 );
    m_AttitudeReadout->color( fl_rgb_color( 248, 250, 252 ) );

    UpdateControlStates();
}

void AircraftDynamicsPanel::UpdateControlStates()
{
    const bool free_modal = ( m_ModeChoice && m_ModeChoice->value() == 1 );
    if ( free_modal )
    {
        m_DistTypeChoice->deactivate();
        m_DistAmpInput->deactivate();
        m_DistWidthInput->deactivate();
        m_ModalChoice->activate();
        m_ModalAmpInput->activate();
    }
    else
    {
        m_DistTypeChoice->activate();
        m_DistAmpInput->activate();
        m_DistWidthInput->activate();
        m_ModalChoice->deactivate();
        m_ModalAmpInput->deactivate();
    }
    const bool man = m_ManualInertiaCheck && ( m_ManualInertiaCheck->value() != 0 );
    if ( man ) { m_IxInput->activate(); m_IyInput->activate(); m_IzInput->activate(); }
    else       { m_IxInput->deactivate(); m_IyInput->deactivate(); m_IzInput->deactivate(); }
}

void AircraftDynamicsPanel::SyncFromAircraft( const AircraftSnapParams& snap, bool recompute_fast )
{
    m_Snap = snap;
    if ( m_VisualWidget ) m_VisualWidget->snap = snap;
    if ( recompute_fast && !m_HighFidelityLoaded )
    {
        RunFastCompute();
    }
    else
    {
        RefreshTableAndInfo();
        UpdateFrameAtTime( m_CurrentTime );
    }
}

void AircraftDynamicsPanel::RunFastCompute()
{
    UpdateControlStates();
    m_HighFidelityLoaded = false;
    m_SolverLabel = "参数化工程近似（快速估算）";
    m_VspDerivSummary.clear();

    const IsaAtm atm = ComputeIsa( m_Snap.alt_m );
    const double rho = std::max( 0.05, atm.rho );
    const double v = std::max( 5.0, m_Snap.speed_ms );
    const double b = std::max( 0.3, m_Snap.span_m );
    const double c = std::max( 0.05, m_Snap.chord_m );
    const double S = b * c;
    const double ar = std::max( 1.5, b / c );
    const double m = std::max( 0.5, m_Snap.mtow_kg );
    const double L = ( m_Snap.config == "flying_wing" )
        ? ( m_Snap.fuselage_enabled ? std::max( m_Snap.fuse_len_m, 1.15 * c ) : 1.15 * c )
        : std::max( m_Snap.fuse_len_m, 3.0 * c );
    const double q = 0.5 * rho * v * v;

    double ix = std::max( m * std::pow( 0.18 * b, 2 ), 1e-3 );
    double iy = std::max( { 3.0 * m * std::pow( 0.30 * c, 2 ), 0.16 * m * std::pow( 0.5 * L, 2 ), 1e-3 } );
    double iz = std::max( m * std::pow( 0.22 * b, 2 ), 1e-3 );
    if ( m_ManualInertiaCheck && m_ManualInertiaCheck->value() )
    {
        const double ux = ReadDouble( m_IxInput, ix );
        const double uy = ReadDouble( m_IyInput, iy );
        const double uz = ReadDouble( m_IzInput, iz );
        if ( ux > 0 && uy > 0 && uz > 0 ) { ix = ux; iy = uy; iz = uz; }
    }
    else
    {
        if ( m_IxInput ) m_IxInput->value( Fmt( ix, 2 ).c_str() );
        if ( m_IyInput ) m_IyInput->value( Fmt( iy, 2 ).c_str() );
        if ( m_IzInput ) m_IzInput->value( Fmt( iz, 2 ).c_str() );
    }
    m_Ix = ix; m_Iy = iy; m_Iz = iz;
    m_SmPct = m_Snap.sm_pct;
    m_SmLabel = ( m_SmPct > 5.0 ) ? "稳定" : ( m_SmPct >= 0.0 ? "弱稳定" : "不稳定" );

    const double cl_alpha = std::max( 0.5, 2.0 * kPi * ar / ( ar + 2.0 ) );
    const double cl_cr = ClampD( m * kGravity / std::max( q * S, 1e-6 ), 0.05, 1.6 );
    const double cd_cr = 0.026 + cl_cr * cl_cr / ( kPi * ar * 0.80 );
    const double ld = std::max( 2.0, cl_cr / cd_cr );
    m_AlphaTrim = ClampD( cl_cr / cl_alpha * 180.0 / kPi, 0.0, 12.0 );

    const bool has_h = ( m_Snap.config != "flying_wing" );
    const bool has_v = ( m_Snap.config != "flying_wing" ) || m_Snap.fw_vtail_enabled || m_Snap.winglet_enabled;
    const double arm = std::max( 0.25, 0.55 * L );

    auto make_2nd = []( const std::string& key, const std::string& label, bool is_lon,
                        double wn, double z ) -> DynModeResult
    {
        DynModeResult r;
        r.key = key; r.label = label; r.longitudinal = is_lon; r.first_order = false;
        r.omega_n = std::max( 1e-5, wn );
        r.zeta = z;
        r.stable = ( z > 0.01 );
        r.sigma = -z * r.omega_n;
        if ( std::fabs( z ) < 1.0 )
        {
            r.omega_d = r.omega_n * std::sqrt( std::max( 0.0, 1.0 - z * z ) );
            r.freq_damped_hz = r.omega_d / ( 2.0 * kPi );
            r.period_s = ( r.freq_damped_hz > 1e-5 ) ? ( 1.0 / r.freq_damped_hz ) : 0.0;
        }
        r.t2_s = ( std::fabs( r.sigma ) > 1e-5 ) ? ( std::log( 2.0 ) / std::fabs( r.sigma ) ) : 0.0;
        r.source = "fast_empirical";
        if ( !r.stable ) r.mil_level = "不满足（发散）";
        else if ( key == "short_period" ) r.mil_level = ( z >= 0.35 && z <= 1.3 ) ? "Level 1" : ( z >= 0.25 ? "Level 2" : "Level 3" );
        else if ( key == "phugoid" ) r.mil_level = ( z >= 0.04 ) ? "Level 1" : ( z >= 0.01 ? "Level 2" : "Level 3" );
        else r.mil_level = ( z >= 0.08 && z * wn >= 0.15 ) ? "Level 1" : ( z >= 0.02 ? "Level 2" : "Level 3" );
        return r;
    };
    auto make_1st = []( const std::string& key, const std::string& label, double tau, bool st ) -> DynModeResult
    {
        DynModeResult r;
        r.key = key; r.label = label; r.longitudinal = false; r.first_order = true;
        r.tau_s = std::max( 0.01, std::fabs( tau ) );
        r.stable = st;
        r.zeta = st ? 1.0 : -1.0;
        r.sigma = st ? ( -1.0 / r.tau_s ) : ( 1.0 / r.tau_s );
        r.omega_n = std::fabs( r.sigma );
        r.t2_s = std::log( 2.0 ) * r.tau_s;
        r.source = "fast_empirical";
        if ( key == "roll" ) r.mil_level = !st ? "不满足" : ( r.tau_s <= 1.0 ? "Level 1" : ( r.tau_s <= 1.4 ? "Level 2" : "Level 3" ) );
        else r.mil_level = st ? "Level 1" : ( r.t2_s >= 20.0 ? "Level 1" : ( r.t2_s >= 12.0 ? "Level 2" : "Level 3" ) );
        return r;
    };

    m_Modes.clear();
    // 1. 短周期
    const double l_t = arm + 0.25 * c;
    const double wn_sp = ClampD( std::sqrt( std::max( 0.02, q * S * cl_alpha * l_t * std::max( std::fabs( m_SmPct ) / 100.0 + 0.06, 0.04 ) / iy ) ), 0.8, 22.0 );
    double z_sp = 0.35 + 0.40 * std::min( m_Snap.vh, 1.2 ) + ( m_Snap.config == "tandem" ? 0.05 : 0.0 );
    if ( !has_h ) z_sp *= 0.60;
    if ( m_SmPct < 0.0 ) z_sp = ClampD( m_SmPct / 60.0, -0.6, -0.05 );
    m_Modes.push_back( make_2nd( "short_period", "短周期", true, wn_sp, ClampD( z_sp, -0.6, 0.95 ) ) );

    // 2. 长周期
    const double wn_ph = ClampD( std::sqrt( 2.0 ) * kGravity / v, 0.02, 2.0 );
    double z_ph = ClampD( 1.0 / ( std::sqrt( 2.0 ) * ld ) + 0.008, 0.01, 0.35 );
    if ( m_SmPct < -5.0 ) z_ph = std::max( 0.005, z_ph * 0.5 );
    m_Modes.push_back( make_2nd( "phugoid", "长周期", true, wn_ph, z_ph ) );

    // 3. 滚转
    const double tau_roll = ClampD( ix / std::max( 1e-9, q * S * b * 0.10 ), 0.03, 2.0 );
    m_Modes.push_back( make_1st( "roll", "滚转  ", tau_roll, true ) );

    // 4. 螺旋
    double sp_idx = 0.30 + 0.08 * m_Snap.dihedral_deg + 0.25 * std::min( m_Snap.vh, 1.5 ) + 0.40 * std::min( m_Snap.vv, 0.2 );
    if ( !has_v ) sp_idx -= 0.20;
    if ( m_SmPct < -5.0 ) sp_idx -= 0.25;
    const double tau_sp = ClampD( ( iz / std::max( 1e-9, q * S * b * 0.0005 ) ) * ( 1.0 + 0.5 * std::min( m_Snap.vh, 1.5 ) ) / std::max( std::fabs( sp_idx ), 0.15 ), 1.5, 400.0 );
    m_Modes.push_back( make_1st( "spiral", "螺旋  ", tau_sp, sp_idx > 0.0 ) );

    // 5. 荷兰滚
    const double cnb = 0.03 + 0.85 * std::min( m_Snap.vv, 0.20 ) + 0.003 * m_Snap.dihedral_deg;
    const double wn_dr = ClampD( std::sqrt( std::max( 1e-6, q * S * b * cnb / iz ) ), 0.5, 12.0 );
    double z_dr = 0.10 + 2.2 * std::min( m_Snap.vv, 0.15 ) + 0.015 * m_Snap.dihedral_deg;
    if ( !has_v ) z_dr -= 0.16;
    if ( m_SmPct < 0.0 ) z_dr -= 0.10 * std::min( 2.0, std::fabs( m_SmPct ) / 10.0 );
    m_Modes.push_back( make_2nd( "dutch_roll", "荷兰滚", false, wn_dr, ClampD( z_dr, -0.4, 0.90 ) ) );

    // 操纵效率
    const double sh_est = std::max( 0.14 * S, m_Snap.vh * S * c / arm );
    const double sv_est = std::max( 0.05 * S, m_Snap.vv * S * b / arm );
    const double sa_est = std::max( 0.06 * S, 0.02 );
    m_EffE = ClampD( ( sh_est / S ) * ( l_t / c ) * 0.35, 0.05, 2.0 );
    m_EffA = ClampD( 0.25 * q * sa_est * ( 0.45 * b ) / ix, 0.08, 20.0 );
    m_EffR = has_v ? ClampD( 0.40 * q * sv_est * arm / iz, 0.05, 20.0 ) : 0.0;

    SimulateSamplesFromCurrentModes();
}

void AircraftDynamicsPanel::SimulateSamplesFromCurrentModes()
{
    UpdateControlStates();
    const int idx_sp = FindModeIndexByKey( m_Modes, "short_period" );
    const int idx_ph = FindModeIndexByKey( m_Modes, "phugoid" );
    const int idx_ro = FindModeIndexByKey( m_Modes, "roll" );
    const int idx_sl = FindModeIndexByKey( m_Modes, "spiral" );
    const int idx_dr = FindModeIndexByKey( m_Modes, "dutch_roll" );
    if ( idx_sp < 0 || idx_ph < 0 || idx_ro < 0 || idx_sl < 0 || idx_dr < 0 ) return;
    const DynModeResult& m_sp = m_Modes[static_cast<size_t>( idx_sp )];
    const DynModeResult& m_ph = m_Modes[static_cast<size_t>( idx_ph )];
    const DynModeResult& m_ro = m_Modes[static_cast<size_t>( idx_ro )];
    const DynModeResult& m_sl = m_Modes[static_cast<size_t>( idx_sl )];
    const DynModeResult& m_dr = m_Modes[static_cast<size_t>( idx_dr )];
    const int mode_slots[5] = { idx_sp, idx_ph, idx_ro, idx_sl, idx_dr };

    const double v = std::max( 5.0, m_Snap.speed_ms );
    const bool free_modal = ( m_ModeChoice && m_ModeChoice->value() == 1 );
    const double sim_time = ClampD( ReadDouble( m_DistSimInput, 10.0 ), 1.0, 60.0 );
    m_SimDuration = sim_time;
    m_Samples.clear();
    const int N = 220;
    const double dt = sim_time / ( N - 1 );

    if ( free_modal )
    {
        const int mi = std::max( 0, std::min( 4, m_ModalChoice ? m_ModalChoice->value() : 0 ) );
        const double amp = ClampD( ReadDouble( m_ModalAmpInput, 18.0 ), 2.0, 45.0 );
        const auto& md = m_Modes[static_cast<size_t>( mode_slots[mi] )];
        for ( int i = 0; i < N; ++i )
        {
            const double t = i * dt;
            const double env = ClampD( std::exp( ClampD( md.sigma * t, -40.0, 10.0 ) ), 0.0, 3.0 );
            const double osc = md.first_order ? 1.0 : std::cos( md.omega_d * t );
            const double val = amp * env * osc;
            DynSamplePoint pt;
            pt.t = t;
            pt.alpha_deg = m_AlphaTrim;
            if ( mi == 0 ) { pt.theta_deg = val; pt.alpha_deg = m_AlphaTrim + 0.75 * val; }
            else if ( mi == 1 ) { pt.theta_deg = val; pt.alpha_deg = m_AlphaTrim + 0.12 * val; }
            else if ( mi == 2 ) { pt.phi_deg = val; }
            else if ( mi == 3 ) { pt.phi_deg = val; pt.psi_deg = 0.45 * val; }
            else { pt.psi_deg = val; pt.phi_deg = 0.55 * amp * env * std::sin( md.omega_d * t ); pt.beta_deg = -0.65 * val; }
            m_Samples.push_back( pt );
        }
    }
    else
    {
        const int di = std::max( 0, std::min( 4, m_DistTypeChoice ? m_DistTypeChoice->value() : 0 ) );
        const double amp = ClampD( ReadDouble( m_DistAmpInput, 5.0 ), 0.1, 30.0 );
        const double width = ClampD( ReadDouble( m_DistWidthInput, 0.35 ), 0.05, 3.0 );
        const double gain_e = std::max( m_EffE, 0.20 );
        const double gain_a = std::max( m_EffA, 0.50 );
        const double gain_r = ( m_EffR < 1e-4 ) ? 0.0 : std::max( m_EffR, 0.30 );

        struct OdeState
        {
            double a_sp = 0.0;
            double a_sp_d = 0.0;
            double th_ph = 0.0;
            double th_ph_d = 0.0;
            double p_st = 0.0;
            double phi_st = 0.0;
            double psi_st = 0.0;
            double psi_d = 0.0;
        };
        auto add_scaled = []( const OdeState& a, const OdeState& b, double s ) -> OdeState
        {
            return {
                a.a_sp + b.a_sp * s,
                a.a_sp_d + b.a_sp_d * s,
                a.th_ph + b.th_ph * s,
                a.th_ph_d + b.th_ph_d * s,
                a.p_st + b.p_st * s,
                a.phi_st + b.phi_st * s,
                a.psi_st + b.psi_st * s,
                a.psi_d + b.psi_d * s
            };
        };

        const double tau_ro = std::max( 0.01, m_ro.tau_s );
        const double tau_sl = std::max( 0.01, m_sl.tau_s );
        const double wn_sp = std::max( 1e-4, m_sp.omega_n );
        const double wn_ph = std::max( 1e-4, m_ph.omega_n );
        const double wn_dr = std::max( 1e-4, m_dr.omega_n );
        const double max_wn = std::max( { wn_sp, wn_ph, wn_dr, 0.1 } );
        const double min_tau = std::min( tau_ro, tau_sl );
        int sub = static_cast<int>( std::ceil( std::max( dt * max_wn / 0.2, dt / ( min_tau * 0.2 ) ) ) );
        sub = std::max( 4, std::min( 64, sub ) );
        const double h = dt / sub;

        auto deriv = [&]( const OdeState& st, double t ) -> OdeState
        {
            const double uu = ( t < width ) ? amp : 0.0;
            double a_cmd = 0.0, ph_cmd = 0.0;
            if ( di == 0 ) { a_cmd = uu * gain_e * 2.0; ph_cmd = uu * gain_e * 1.1; }
            else if ( di == 3 ) { const double ag = ( t < width ) ? std::atan2( amp, v ) * 180.0 / kPi : 0.0; a_cmd = ag; ph_cmd = ag * 0.65; }
            OdeState d;
            d.a_sp = st.a_sp_d;
            d.a_sp_d = -2.0 * m_sp.zeta * wn_sp * st.a_sp_d - wn_sp * wn_sp * ( st.a_sp - a_cmd );
            d.th_ph = st.th_ph_d;
            d.th_ph_d = -2.0 * m_ph.zeta * wn_ph * st.th_ph_d - wn_ph * wn_ph * ( st.th_ph - 0.30 * ph_cmd );
            if ( di == 1 )
            {
                const double p_ss = gain_a * uu;
                d.p_st = -st.p_st / tau_ro + p_ss / tau_ro;
                const double tau_phi = ClampD( 0.18 * tau_sl, 1.8, 8.0 );
                const double phi_dec = m_sl.stable ? ( -st.phi_st / tau_phi ) : ( st.phi_st / std::max( tau_sl, 6.0 ) );
                d.phi_st = st.p_st + phi_dec;
                d.psi_st = -0.08 * st.p_st - st.psi_st / 2.5;
            }
            else if ( di == 2 || di == 4 )
            {
                const double cmd = ( di == 2 ) ? ( gain_r * uu * 3.0 ) : ( ( t < width ? std::atan2( amp, v ) * 180.0 / kPi : 0.0 ) * 1.5 );
                d.psi_d = -2.0 * m_dr.zeta * wn_dr * st.psi_d - wn_dr * wn_dr * ( st.psi_st - cmd );
                d.psi_st = st.psi_d;
            }
            return d;
        };

        OdeState st{};
        for ( int i = 0; i < N; ++i )
        {
            const double t_now = i * dt;
            const double u = ( t_now < width ) ? amp : 0.0;
            if ( di == 2 || di == 4 )
            {
                st.phi_st = ( di == 2 ? 0.18 : 0.22 ) * st.psi_st;
            }
            DynSamplePoint pt;
            pt.t = t_now;
            pt.input_val = u;
            pt.theta_deg = ClampD( st.a_sp * 0.85 + st.th_ph, -120.0, 120.0 );
            pt.alpha_deg = ClampD( m_AlphaTrim + st.a_sp, -45.0, 45.0 );
            pt.phi_deg   = ClampD( st.phi_st, -120.0, 120.0 );
            pt.psi_deg   = ClampD( st.psi_st, -120.0, 120.0 );
            pt.beta_deg  = ClampD( ( di == 1 ? -0.20 * st.psi_st : ( di == 2 ? -0.45 * st.psi_st : ( di == 4 ? ( ( t_now < width ? std::atan2( amp, v ) * 180.0 / kPi : std::atan2( amp, v ) * 180.0 / kPi * std::exp( -( t_now - width ) / 0.8 ) ) - 0.35 * st.psi_st ) : 0.0 ) ) ), -45.0, 45.0 );
            m_Samples.push_back( pt );

            for ( int s = 0; s < sub; ++s )
            {
                const double t = t_now + s * h;
                const OdeState k1 = deriv( st, t );
                const OdeState k2 = deriv( add_scaled( st, k1, 0.5 * h ), t + 0.5 * h );
                const OdeState k3 = deriv( add_scaled( st, k2, 0.5 * h ), t + 0.5 * h );
                const OdeState k4 = deriv( add_scaled( st, k3, h ), t + h );
                const double c6 = h / 6.0;
                st.a_sp    = ClampD( st.a_sp    + c6 * ( k1.a_sp    + 2.0 * k2.a_sp    + 2.0 * k3.a_sp    + k4.a_sp ),    -1e4, 1e4 );
                st.a_sp_d  = ClampD( st.a_sp_d  + c6 * ( k1.a_sp_d  + 2.0 * k2.a_sp_d  + 2.0 * k3.a_sp_d  + k4.a_sp_d ),  -1e4, 1e4 );
                st.th_ph   = ClampD( st.th_ph   + c6 * ( k1.th_ph   + 2.0 * k2.th_ph   + 2.0 * k3.th_ph   + k4.th_ph ),   -1e4, 1e4 );
                st.th_ph_d = ClampD( st.th_ph_d + c6 * ( k1.th_ph_d + 2.0 * k2.th_ph_d + 2.0 * k3.th_ph_d + k4.th_ph_d ), -1e4, 1e4 );
                st.p_st    = ClampD( st.p_st    + c6 * ( k1.p_st    + 2.0 * k2.p_st    + 2.0 * k3.p_st    + k4.p_st ),    -1e4, 1e4 );
                st.phi_st  = ClampD( st.phi_st  + c6 * ( k1.phi_st  + 2.0 * k2.phi_st  + 2.0 * k3.phi_st  + k4.phi_st ),  -1e4, 1e4 );
                st.psi_st  = ClampD( st.psi_st  + c6 * ( k1.psi_st  + 2.0 * k2.psi_st  + 2.0 * k3.psi_st  + k4.psi_st ),  -1e4, 1e4 );
                st.psi_d   = ClampD( st.psi_d   + c6 * ( k1.psi_d   + 2.0 * k2.psi_d   + 2.0 * k3.psi_d   + k4.psi_d ),   -1e4, 1e4 );
            }
        }
    }

    if ( m_TimeSlider )
    {
        m_TimeSlider->bounds( 0.0, m_SimDuration );
        if ( m_CurrentTime > m_SimDuration ) m_CurrentTime = 0.0;
        m_TimeSlider->value( m_CurrentTime );
    }
    RefreshTableAndInfo();
    UpdateFrameAtTime( m_CurrentTime );
}

bool AircraftDynamicsPanel::LoadFromUiFile( const std::string& path )
{
    std::ifstream in( WidenUtf8( path ), std::ios::binary );
    if ( !in ) return false;

    std::vector<DynModeResult> new_modes;
    std::vector<DynSamplePoint> new_pts;
    std::string solver_lbl = "VSPAERO -stab 高保真动稳定性求解";
    std::string analysis_mode = "vspaero_high_fidelity";
    double sm_pct = m_SmPct, ix = m_Ix, iy = m_Iy, iz = m_Iz;
    double eff_e = m_EffE, eff_a = m_EffA, eff_r = m_EffR, a_trim = m_AlphaTrim;
    std::string sm_lbl = m_SmLabel;
    std::string dist_type;
    double dist_sim = m_SimDuration;
    std::ostringstream deriv_ss;

    std::string line;
    while ( std::getline( in, line ) )
    {
        if ( !line.empty() && line.back() == '\r' ) line.pop_back();
        if ( line.empty() ) continue;
        const size_t eq = line.find( '=' );
        if ( eq == std::string::npos ) continue;
        const std::string k = line.substr( 0, eq );
        const std::string v = line.substr( eq + 1 );
        if ( k == "analysis_mode" ) analysis_mode = v;
        else if ( k == "solver_label" ) solver_lbl = v;
        else if ( k == "sm_pct" ) sm_pct = SafeStod( v, sm_pct );
        else if ( k == "sm_label" ) sm_lbl = v;
        else if ( k == "ix" ) ix = SafeStod( v, ix );
        else if ( k == "iy" ) iy = SafeStod( v, iy );
        else if ( k == "iz" ) iz = SafeStod( v, iz );
        else if ( k == "eff_e" ) eff_e = SafeStod( v, eff_e );
        else if ( k == "eff_a" ) eff_a = SafeStod( v, eff_a );
        else if ( k == "eff_r" ) eff_r = SafeStod( v, eff_r );
        else if ( k == "alpha_trim" ) a_trim = SafeStod( v, a_trim );
        else if ( k == "dist_type" ) dist_type = v;
        else if ( k == "dist_sim" ) dist_sim = SafeStod( v, dist_sim );
        else if ( k == "deriv_cl_alpha_per_rad" ) deriv_ss << "CLa=" << v << " ";
        else if ( k == "deriv_cm_alpha_per_rad" ) deriv_ss << "CMa=" << v << " ";
        else if ( k == "deriv_cm_q" ) deriv_ss << "CMq=" << v << "\n";
        else if ( k == "deriv_cn_beta_per_rad" ) deriv_ss << "Cnb=" << v << " ";
        else if ( k == "deriv_cl_p" ) deriv_ss << "Clp=" << v << " ";
        else if ( k == "deriv_cn_r" ) deriv_ss << "Cnr=" << v;
        else if ( k == "mode" )
        {
            const auto cols = SplitPipe( v );
            if ( cols.size() >= 12 )
            {
                DynModeResult m;
                m.key = cols[0];
                m.longitudinal = ( m.key == "short_period" || m.key == "phugoid" );
                m.first_order = ( m.key == "roll" || m.key == "spiral" );
                for ( int i = 0; i < 5; ++i ) if ( m.key == kDynModeKeys[i] ) m.label = kDynModeShortLabels[i];
                if ( m.label.empty() ) m.label = m.key;
                m.omega_n        = SafeStod( cols[1] );
                m.zeta           = SafeStod( cols[2] );
                m.freq_damped_hz = SafeStod( cols[3] );
                m.period_s       = SafeStod( cols[4] );
                m.tau_s          = SafeStod( cols[5] );
                m.t2_s           = SafeStod( cols[6] );
                m.sigma          = SafeStod( cols[7] );
                m.omega_d        = SafeStod( cols[8] );
                m.stable         = ( cols[9] == "1" );
                m.source         = cols[10];
                m.mil_level      = cols[11];
                new_modes.push_back( std::move( m ) );
            }
        }
        else if ( k == "pt" )
        {
            const auto cols = SplitPipe( v );
            if ( cols.size() >= 7 )
            {
                DynSamplePoint pt;
                pt.t = SafeStod( cols[0] );
                pt.theta_deg = SafeStod( cols[1] );
                pt.phi_deg = SafeStod( cols[2] );
                pt.psi_deg = SafeStod( cols[3] );
                pt.alpha_deg = SafeStod( cols[4] );
                pt.beta_deg = SafeStod( cols[5] );
                pt.input_val = SafeStod( cols[6] );
                new_pts.push_back( pt );
            }
        }
    }

    if ( new_modes.empty() || new_pts.empty() ) return false;

    m_HighFidelityLoaded = ( analysis_mode == "vspaero_high_fidelity" );
    m_SolverLabel = solver_lbl;
    m_SmPct = sm_pct;
    m_SmLabel = sm_lbl;
    m_Ix = ix; m_Iy = iy; m_Iz = iz;
    m_EffE = eff_e; m_EffA = eff_a; m_EffR = eff_r;
    m_AlphaTrim = a_trim;
    m_VspDerivSummary = TrimStr( deriv_ss.str() );
    m_Modes = std::move( new_modes );
    m_Samples = std::move( new_pts );
    m_SimDuration = std::max( 0.5, m_Samples.back().t > 0.1 ? m_Samples.back().t : dist_sim );

    if ( !dist_type.empty() && m_DistTypeChoice )
    {
        for ( int i = 0; i < 5; ++i )
        {
            if ( dist_type == kDynDistKeys[i] ) { m_DistTypeChoice->value( i ); break; }
        }
    }
    if ( m_ModeChoice ) m_ModeChoice->value( 0 );
    if ( m_TimeSlider )
    {
        m_TimeSlider->bounds( 0.0, m_SimDuration );
        m_CurrentTime = std::min( 0.40, m_SimDuration * 0.15 );
        m_TimeSlider->value( m_CurrentTime );
    }
    UpdateControlStates();
    RefreshTableAndInfo();
    UpdateFrameAtTime( m_CurrentTime );
    return true;
}

void AircraftDynamicsPanel::RefreshTableAndInfo()
{
    if ( m_ModesBrowser )
    {
        m_ModesBrowser->clear();
        m_ModesBrowser->add( "@b模态\t@bF1/τ\t@bT(s)\t@bζ\t@bt½/t2\t@b品质·来源" );
        for ( const auto& m : m_Modes )
        {
            char ft[24];
            if ( !m.first_order && m.freq_damped_hz > 1e-4 )
                std::snprintf( ft, sizeof( ft ), "%.2f Hz", m.freq_damped_hz );
            else
                std::snprintf( ft, sizeof( ft ), "τ=%.2fs", m.tau_s );
            char per[12];
            if ( m.period_s > 1e-4 ) std::snprintf( per, sizeof( per ), "%.2f", m.period_s );
            else std::snprintf( per, sizeof( per ), "—" );
            char row[180];
            const char* src_s = ( m.source == "vspaero" ) ? "VSPAERO" : "快速";
            std::snprintf( row, sizeof( row ), "%s\t%s\t%s\t%.2f\t%s%.2f\t%s·%s",
                           TrimStr( m.label ).c_str(), ft, per, m.zeta,
                           m.stable ? "t½=" : "t2=", m.t2_s,
                           MilShort( m.mil_level ).c_str(), src_s );
            m_ModesBrowser->add( row );
        }
    }

    if ( m_InfoBox )
    {
        std::ostringstream ss;
        ss << "求解源: " << ( m_HighFidelityLoaded ? "[VSPAERO -stab 高保真]" : "[快速参数估算]" ) << "\n";
        ss << "静稳SM: " << Fmt( m_SmPct, 1 ) << "%MAC (" << m_SmLabel << ")  V=" << Fmt( m_Snap.speed_ms, 1 ) << "m/s\n";
        ss << "惯量I : Ix=" << Fmt( m_Ix, 2 ) << " Iy=" << Fmt( m_Iy, 2 ) << " Iz=" << Fmt( m_Iz, 2 ) << "\n";
        ss << "舵效  : 升=" << Fmt( m_EffE, 2 ) << " 副=" << Fmt( m_EffA, 2 ) << " 方=" << Fmt( m_EffR, 2 );
        if ( !m_VspDerivSummary.empty() ) ss << "\n" << m_VspDerivSummary;
        m_InfoBox->value( ss.str().c_str() );
    }

    const bool free_modal = ( m_ModeChoice && m_ModeChoice->value() == 1 );
    bool is_lon = true;
    if ( free_modal )
    {
        const int mi = std::max( 0, std::min( 4, m_ModalChoice ? m_ModalChoice->value() : 0 ) );
        is_lon = ( mi == 0 || mi == 1 );
    }
    else
    {
        const int di = std::max( 0, std::min( 4, m_DistTypeChoice ? m_DistTypeChoice->value() : 0 ) );
        is_lon = ( di == 0 || di == 3 );
    }

    if ( m_CurveWidget )
    {
        m_CurveWidget->samples = m_Samples;
        m_CurveWidget->longitudinal = is_lon;
        m_CurveWidget->free_modal = free_modal;
        m_CurveWidget->alpha_trim = m_AlphaTrim;
        m_CurveWidget->duration = m_SimDuration;
        m_CurveWidget->current_t = m_CurrentTime;
        m_CurveWidget->redraw();
    }
    if ( m_VisualWidget )
    {
        m_VisualWidget->snap = m_Snap;
        m_VisualWidget->modes = m_Modes;
        m_VisualWidget->mode_badge = m_HighFidelityLoaded ? "来源: VSPAERO -stab" : "来源: 快速参数估算";
        m_VisualWidget->redraw();
    }
}

void AircraftDynamicsPanel::UpdateFrameAtTime( double t_s )
{
    m_CurrentTime = ClampD( t_s, 0.0, m_SimDuration );
    DynSamplePoint cur{};
    if ( !m_Samples.empty() )
    {
        auto it = std::lower_bound( m_Samples.begin(), m_Samples.end(), m_CurrentTime,
                                    []( const DynSamplePoint& pt, double t ) { return pt.t < t; } );
        if ( it == m_Samples.begin() )
        {
            cur = m_Samples.front();
        }
        else if ( it == m_Samples.end() )
        {
            cur = m_Samples.back();
        }
        else
        {
            const DynSamplePoint& a = *( it - 1 );
            const DynSamplePoint& b = *it;
            const double span = b.t - a.t;
            const double u = ( span > 1e-9 ) ? ClampD( ( m_CurrentTime - a.t ) / span, 0.0, 1.0 ) : 0.0;
            cur.t         = m_CurrentTime;
            cur.theta_deg = a.theta_deg + u * ( b.theta_deg - a.theta_deg );
            cur.phi_deg   = a.phi_deg   + u * ( b.phi_deg   - a.phi_deg );
            cur.psi_deg   = a.psi_deg   + u * ( b.psi_deg   - a.psi_deg );
            cur.alpha_deg = a.alpha_deg + u * ( b.alpha_deg - a.alpha_deg );
            cur.beta_deg  = a.beta_deg  + u * ( b.beta_deg  - a.beta_deg );
            cur.input_val = a.input_val + u * ( b.input_val - a.input_val );
        }
    }
    if ( m_CurveWidget )
    {
        m_CurveWidget->current_t = m_CurrentTime;
        m_CurveWidget->redraw();
    }
    if ( m_VisualWidget )
    {
        m_VisualWidget->theta_deg = cur.theta_deg;
        m_VisualWidget->phi_deg = cur.phi_deg;
        m_VisualWidget->psi_deg = cur.psi_deg;
        m_VisualWidget->alpha_deg = cur.alpha_deg;
        m_VisualWidget->beta_deg = cur.beta_deg;
        m_VisualWidget->current_t = m_CurrentTime;

        double de = 0.0, da = 0.0, dr = 0.0;
        const bool free_modal = ( m_ModeChoice && m_ModeChoice->value() == 1 );
        if ( !free_modal )
        {
            const int di = std::max( 0, std::min( 4, m_DistTypeChoice ? m_DistTypeChoice->value() : 0 ) );
            if ( di == 0 ) de = -ClampD( cur.input_val * 2.8, -26.0, 26.0 );
            else if ( di == 1 ) da = ClampD( cur.input_val * 2.8, -26.0, 26.0 );
            else if ( di == 2 ) dr = ClampD( cur.input_val * 2.8, -26.0, 26.0 );
        }
        m_VisualWidget->elevator_deg = de;
        m_VisualWidget->aileron_deg = da;
        m_VisualWidget->rudder_deg = dr;
        m_VisualWidget->redraw();
    }
    if ( m_AttitudeReadout )
    {
        std::ostringstream ss;
        ss << "t=" << Fmt( m_CurrentTime, 2 ) << "s / " << Fmt( m_SimDuration, 1 ) << "s   "
           << "θ=" << Fmt( cur.theta_deg, 2 ) << "°  φ=" << Fmt( cur.phi_deg, 2 ) << "°\n"
           << "ψ=" << Fmt( cur.psi_deg, 2 ) << "°   α=" << Fmt( cur.alpha_deg, 2 )
           << "°   β=" << Fmt( cur.beta_deg, 2 ) << "°";
        m_AttitudeReadout->value( ss.str().c_str() );
    }
}

std::string AircraftDynamicsPanel::BuildDynamicsParamsJson() const
{
    const int di = std::max( 0, std::min( 4, m_DistTypeChoice ? m_DistTypeChoice->value() : 0 ) );
    const double amp = ClampD( ReadDouble( m_DistAmpInput, 5.0 ), 0.1, 30.0 );
    const double width = ClampD( ReadDouble( m_DistWidthInput, 0.35 ), 0.05, 3.0 );
    const double sim = ClampD( ReadDouble( m_DistSimInput, 10.0 ), 1.0, 60.0 );
    const bool man = m_ManualInertiaCheck && ( m_ManualInertiaCheck->value() != 0 );
    const double ix_ov = ReadDouble( m_IxInput, 0.0 );
    const double iy_ov = ReadDouble( m_IyInput, 0.0 );
    const double iz_ov = ReadDouble( m_IzInput, 0.0 );
    const bool valid_override = man && ix_ov > 0.0 && iy_ov > 0.0 && iz_ov > 0.0;

    std::ostringstream ss;
    ss << std::fixed << std::setprecision( 4 );
    ss << "{\n";
    ss << "    \"disturbance\": {\n";
    ss << "      \"type\": \"" << kDynDistKeys[di] << "\",\n";
    ss << "      \"amplitude\": " << amp << ",\n";
    ss << "      \"pulse_width_s\": " << width << ",\n";
    ss << "      \"sim_time_s\": " << sim << "\n";
    ss << "    },\n";
    ss << "    \"manual_inertia\": " << ( valid_override ? "true" : "false" );
    if ( valid_override )
    {
        ss << ",\n    \"inertia_override\": { \"ix\": " << ix_ov
           << ", \"iy\": " << iy_ov
           << ", \"iz\": " << iz_ov << " }\n";
    }
    else
    {
        ss << "\n";
    }
    ss << "  }";
    return ss.str();
}

void AircraftDynamicsPanel::SetVisualView( int view_mode )
{
    m_VisualMode = ( view_mode == 1 ) ? 1 : 0;
    if ( m_VisualWidget )
    {
        m_VisualWidget->view_mode = m_VisualMode;
        m_VisualWidget->redraw();
    }
    if ( m_View3DBtn && m_ViewSPlaneBtn )
    {
        m_View3DBtn->color( m_VisualMode == 0 ? fl_rgb_color( 219, 234, 254 ) : FL_BACKGROUND_COLOR );
        m_View3DBtn->labelfont( m_VisualMode == 0 ? FL_HELVETICA_BOLD : FL_HELVETICA );
        m_ViewSPlaneBtn->color( m_VisualMode == 1 ? fl_rgb_color( 219, 234, 254 ) : FL_BACKGROUND_COLOR );
        m_ViewSPlaneBtn->labelfont( m_VisualMode == 1 ? FL_HELVETICA_BOLD : FL_HELVETICA );
        m_View3DBtn->redraw();
        m_ViewSPlaneBtn->redraw();
    }
}

void AircraftDynamicsPanel::StopAnimation()
{
    m_Playing = false;
    Fl::remove_timeout( TimerCB, this );
    if ( m_PlayBtn ) { m_PlayBtn->label( "▶ 播放" ); m_PlayBtn->redraw(); }
}

void AircraftDynamicsPanel::ResetPlayback()
{
    StopAnimation();
    m_CurrentTime = 0.0;
    if ( m_TimeSlider ) m_TimeSlider->value( 0.0 );
    UpdateFrameAtTime( 0.0 );
}

void AircraftDynamicsPanel::TogglePlay()
{
    if ( m_Playing )
    {
        StopAnimation();
    }
    else
    {
        if ( m_CurrentTime >= m_SimDuration - 0.02 ) m_CurrentTime = 0.0;
        m_Playing = true;
        m_LastTickTime = std::chrono::steady_clock::now();
        if ( m_PlayBtn ) { m_PlayBtn->label( "⏸ 暂停" ); m_PlayBtn->redraw(); }
        Fl::remove_timeout( TimerCB, this );
        Fl::add_timeout( 0.033, TimerCB, this );
    }
}

void AircraftDynamicsPanel::OnTimerTick()
{
    if ( !m_Playing || !visible_r() )
    {
        StopAnimation();
        return;
    }
    const auto now = std::chrono::steady_clock::now();
    const double elapsed = std::chrono::duration<double>( now - m_LastTickTime ).count();
    m_LastTickTime = now;
    const double dt = ClampD( elapsed, 0.005, 0.25 );
    static const double kSpeeds[3] = { 0.5, 1.0, 2.0 };
    const int si = std::max( 0, std::min( 2, m_SpeedChoice ? m_SpeedChoice->value() : 1 ) );
    m_CurrentTime += dt * kSpeeds[si];
    if ( m_CurrentTime >= m_SimDuration ) m_CurrentTime = 0.0;
    if ( m_TimeSlider ) m_TimeSlider->value( m_CurrentTime );
    UpdateFrameAtTime( m_CurrentTime );
    Fl::repeat_timeout( 0.033, TimerCB, this );
}

void AircraftDynamicsPanel::ExportCsvFile()
{
    Fl_Native_File_Chooser chooser;
    chooser.title( "导出动稳定性时间响应 CSV" );
    chooser.type( Fl_Native_File_Chooser::BROWSE_SAVE_FILE );
    chooser.filter( "CSV 表格\t*.csv\n所有文件\t*.*" );
    chooser.preset_file( "dynamics_response.csv" );
    if ( chooser.show() != 0 || !chooser.filename() ) return;
    std::string path = chooser.filename();
    if ( path.size() < 4 || LowerStr( path.substr( path.size() - 4 ) ) != ".csv" ) path += ".csv";
    std::ofstream out( WidenUtf8( path ), std::ios::binary | std::ios::trunc );
    if ( !out ) { if ( m_Cbs.on_status ) m_Cbs.on_status( "导出 CSV 失败: " + path, true ); return; }
    out << "\xEF\xBB\xBF" << "t,theta_deg,phi_deg,psi_deg,alpha_deg,beta_deg,input\n";
    for ( const auto& p : m_Samples )
    {
        out << Fmt( p.t, 4 ) << "," << Fmt( p.theta_deg, 4 ) << "," << Fmt( p.phi_deg, 4 ) << ","
            << Fmt( p.psi_deg, 4 ) << "," << Fmt( p.alpha_deg, 4 ) << "," << Fmt( p.beta_deg, 4 ) << ","
            << Fmt( p.input_val, 4 ) << "\n";
    }
    out.flush();
    if ( !out )
    {
        if ( m_Cbs.on_status ) m_Cbs.on_status( "导出 CSV 失败（磁盘可能已满）: " + path, true );
        return;
    }
    if ( m_Cbs.on_status ) m_Cbs.on_status( "已导出动稳定性响应 CSV: " + path, false );
}

void AircraftDynamicsPanel::ExportMdFile()
{
    Fl_Native_File_Chooser chooser;
    chooser.title( "导出动稳定性分析报告 Markdown" );
    chooser.type( Fl_Native_File_Chooser::BROWSE_SAVE_FILE );
    chooser.filter( "Markdown 文档\t*.md\n所有文件\t*.*" );
    chooser.preset_file( "dynamics_report.md" );
    if ( chooser.show() != 0 || !chooser.filename() ) return;
    std::string path = chooser.filename();
    if ( path.size() < 3 || LowerStr( path.substr( path.size() - 3 ) ) != ".md" ) path += ".md";
    std::ofstream out( WidenUtf8( path ), std::ios::binary | std::ios::trunc );
    if ( !out ) { if ( m_Cbs.on_status ) m_Cbs.on_status( "导出 MD 失败: " + path, true ); return; }
    out << "# 飞行器动稳定性与操纵性分析报告\n\n";
    out << "- 求解模式：" << m_SolverLabel << "\n";
    out << "- 静稳定裕度：" << Fmt( m_SmPct, 2 ) << "% MAC（" << m_SmLabel << "）\n";
    out << "- 三轴转动惯量：Ix=" << Fmt( m_Ix, 3 ) << ", Iy=" << Fmt( m_Iy, 3 ) << ", Iz=" << Fmt( m_Iz, 3 ) << " kg·m²\n";
    out << "- 三轴操纵效率：升降舵=" << Fmt( m_EffE, 3 ) << " deg/deg，副翼=" << Fmt( m_EffA, 3 ) << " deg/s/deg，方向舵=" << Fmt( m_EffR, 3 ) << " deg/s/deg\n\n";
    out << "| 模态 | F1 / τ | 周期 (s) | 阻尼比 ζ | t½ / t2 (s) | 品质等级 | 来源 |\n|---|---|---:|---:|---:|---|---|\n";
    for ( const auto& m : m_Modes )
    {
        out << "| " << TrimStr( m.label ) << " | "
            << ( !m.first_order && m.freq_damped_hz > 1e-4 ? ( Fmt( m.freq_damped_hz, 3 ) + " Hz" ) : ( "τ=" + Fmt( m.tau_s, 3 ) + " s" ) )
            << " | " << ( m.period_s > 1e-4 ? Fmt( m.period_s, 2 ) : "—" )
            << " | " << Fmt( m.zeta, 3 ) << " | " << ( m.stable ? "t½=" : "t2=" ) << Fmt( m.t2_s, 2 )
            << " | " << m.mil_level << " | " << ( m.source == "vspaero" ? "VSPAERO" : "快速近似" ) << " |\n";
    }
    out.flush();
    if ( !out )
    {
        if ( m_Cbs.on_status ) m_Cbs.on_status( "导出 MD 失败（磁盘可能已满）: " + path, true );
        return;
    }
    if ( m_Cbs.on_status ) m_Cbs.on_status( "已导出动稳定性报告 Markdown: " + path, false );
}

void AircraftDynamicsPanel::ChangedCB( Fl_Widget* w, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( !p ) return;
    if ( p->m_HighFidelityLoaded && w != p->m_ManualInertiaCheck &&
         w != p->m_IxInput && w != p->m_IyInput && w != p->m_IzInput )
    {
        p->SimulateSamplesFromCurrentModes();
    }
    else
    {
        p->RunFastCompute();
    }
}
void AircraftDynamicsPanel::FastRefreshCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( p ) p->RunFastCompute();
}
void AircraftDynamicsPanel::HfSolveCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( p && p->m_Cbs.on_dynamics_hf_solve ) p->m_Cbs.on_dynamics_hf_solve();
}
void AircraftDynamicsPanel::ExportCsvCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( p ) p->ExportCsvFile();
}
void AircraftDynamicsPanel::ExportMdCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( p ) p->ExportMdFile();
}
void AircraftDynamicsPanel::ModeBrowserCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( !p || !p->m_ModesBrowser ) return;
    const int line = p->m_ModesBrowser->value();
    const int idx = line - 2;
    if ( idx >= 0 && static_cast<size_t>( idx ) < p->m_Modes.size() )
    {
        const std::string& key = p->m_Modes[static_cast<size_t>( idx )].key;
        int choice_idx = -1;
        for ( int k = 0; k < 5; ++k )
        {
            if ( key == kDynModeKeys[k] ) { choice_idx = k; break; }
        }
        if ( choice_idx >= 0 && p->m_ModalChoice ) p->m_ModalChoice->value( choice_idx );
        if ( p->m_ModeChoice && p->m_ModeChoice->value() == 1 )
        {
            p->SimulateSamplesFromCurrentModes();
        }
    }
}
void AircraftDynamicsPanel::View3DCB( Fl_Widget*, void* d ) { static_cast<AircraftDynamicsPanel*>( d )->SetVisualView( 0 ); }
void AircraftDynamicsPanel::ViewSPlaneCB( Fl_Widget*, void* d ) { static_cast<AircraftDynamicsPanel*>( d )->SetVisualView( 1 ); }
void AircraftDynamicsPanel::PlayCB( Fl_Widget*, void* d ) { static_cast<AircraftDynamicsPanel*>( d )->TogglePlay(); }
void AircraftDynamicsPanel::ResetCB( Fl_Widget*, void* d ) { static_cast<AircraftDynamicsPanel*>( d )->ResetPlayback(); }
void AircraftDynamicsPanel::TimeSliderCB( Fl_Widget*, void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( p && p->m_TimeSlider ) p->UpdateFrameAtTime( p->m_TimeSlider->value() );
}
void AircraftDynamicsPanel::TimerCB( void* d )
{
    auto* p = static_cast<AircraftDynamicsPanel*>( d );
    if ( p ) p->OnTimerTick();
}
