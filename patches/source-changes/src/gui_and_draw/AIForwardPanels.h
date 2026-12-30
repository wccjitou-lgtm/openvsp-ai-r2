//
// OpenVSP R2 Embedded Forward Design Panels (Native FLTK)
// Released under the NASA Open Source Agreement (NOSA) version 1.3.
//
// Provides native, embedded parametric forward-design UI for all three
// OpenVSP AI R2 design domains (Aircraft, Propeller, Airfoil) directly inside
// AIDesignWindow — no external browser or popup webpage.
//

#ifndef AI_FORWARD_PANELS_H
#define AI_FORWARD_PANELS_H

#include <chrono>
#include <functional>
#include <string>
#include <vector>

#include <FL/Fl_Group.H>

class Fl_Box;
class Fl_Button;
class Fl_Check_Button;
class Fl_Choice;
class Fl_Float_Input;
class Fl_Hold_Browser;
class Fl_Hor_Value_Slider;
class Fl_Input;
class Fl_Int_Input;
class Fl_Multiline_Output;
class Fl_Tabs;

class AircraftPreviewWidget;
class PropellerPreviewWidget;
class AirfoilPreviewWidget;
class DynamicsCurveWidget;
class AircraftAttitudeWidget;

struct AircraftSnapParams
{
    std::string config = "conventional";
    std::string engine = "electric";
    double span_m = 4.5;
    double chord_m = 0.55;
    double mtow_kg = 25.0;
    double speed_ms = 25.0;
    double alt_m = 1000.0;
    double dihedral_deg = 3.0;
    double tail_dihedral_deg = 38.0;
    double sweep_deg = 3.0;
    double taper = 0.60;
    double fuse_len_m = 2.8;
    double fuse_dia_m = 0.28;
    double vh = 0.55;
    double vv = 0.04;
    double sm_pct = 10.0;
    double cg_pct = 25.0;
    double np_pct = 35.0;
    double winglet_scale = 1.0;
    double canard_scale = 1.0;
    double tandem_scale = 1.0;
    bool fuselage_enabled = true;
    bool twin_vtail = false;
    bool winglet_enabled = false;
    bool fw_vtail_enabled = false;
};

struct AIForwardCallbacks
{
    std::function<void()> on_quick_model;
    std::function<void()> on_prop_generate_animation;
    std::function<void()> on_dynamics_hf_solve;
    std::function<void( const std::string& prompt_text )> on_sync_prompt;
    std::function<void( const std::string& msg, bool is_error )> on_status;
    std::function<std::string()> resolve_ai_dir;
};

// ===========================================================================
// 1. 整机飞行器正向设计面板
// ===========================================================================
class AircraftForwardPanel : public Fl_Group
{
public:
    AircraftForwardPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs );

    std::string BuildForwardParamsJson( bool quick_model_only ) const;
    std::string BuildNaturalLanguageSummary() const;
    AircraftSnapParams GetSnapshot() const;
    void ApplyPreset( const std::string& config_id );
    void ResetShapeSliders();
    void RefreshLiveCheck();

private:
    void BuildUI();
    void UpdateControlStates();
    void OnConfigChanged();

    static void ChangedCB( Fl_Widget*, void* data );
    static void ConfigChangedCB( Fl_Widget*, void* data );
    static void PresetConvCB( Fl_Widget*, void* data );
    static void PresetVTailCB( Fl_Widget*, void* data );
    static void PresetFWCB( Fl_Widget*, void* data );
    static void PresetCanardCB( Fl_Widget*, void* data );
    static void PresetTandemCB( Fl_Widget*, void* data );
    static void ResetShapeCB( Fl_Widget*, void* data );
    static void QuickModelCB( Fl_Widget*, void* data );
    static void SyncPromptCB( Fl_Widget*, void* data );

    AIForwardCallbacks m_Cbs;
    Fl_Tabs* m_SubTabs = nullptr;
    int m_LastConfigIdx = 0;

    // 基本参数与部件
    Fl_Choice* m_ConfigChoice = nullptr;
    Fl_Choice* m_EngineChoice = nullptr;
    Fl_Check_Button* m_FuseCheck = nullptr;
    Fl_Check_Button* m_TwinVTailCheck = nullptr;
    Fl_Check_Button* m_WingletCheck = nullptr;
    Fl_Check_Button* m_FWVTailCheck = nullptr;

    Fl_Float_Input* m_SpanInput = nullptr;
    Fl_Float_Input* m_ChordInput = nullptr;
    Fl_Float_Input* m_MtowInput = nullptr;
    Fl_Float_Input* m_PayloadInput = nullptr;
    Fl_Float_Input* m_SpeedInput = nullptr;
    Fl_Float_Input* m_AltInput = nullptr;
    Fl_Float_Input* m_StallInput = nullptr;
    Fl_Choice* m_AirfoilChoice = nullptr;
    Fl_Choice* m_CgModeChoice = nullptr;
    Fl_Float_Input* m_SmInput = nullptr;
    Fl_Float_Input* m_CgInput = nullptr;
    Fl_Float_Input* m_VhInput = nullptr;
    Fl_Float_Input* m_VvInput = nullptr;
    Fl_Input* m_NameInput = nullptr;

    // 外形滑块
    Fl_Hor_Value_Slider* m_TaperSlider = nullptr;
    Fl_Hor_Value_Slider* m_SweepSlider = nullptr;
    Fl_Hor_Value_Slider* m_DihedralSlider = nullptr;
    Fl_Hor_Value_Slider* m_TwistSlider = nullptr;
    Fl_Hor_Value_Slider* m_IncidenceSlider = nullptr;
    Fl_Hor_Value_Slider* m_TailDihSlider = nullptr;
    Fl_Hor_Value_Slider* m_FuseLenSlider = nullptr;
    Fl_Hor_Value_Slider* m_FuseDiaSlider = nullptr;
    Fl_Hor_Value_Slider* m_WingletScaleSlider = nullptr;
    Fl_Hor_Value_Slider* m_CanardScaleSlider = nullptr;
    Fl_Hor_Value_Slider* m_CanardIncSlider = nullptr;
    Fl_Hor_Value_Slider* m_TandemScaleSlider = nullptr;
    Fl_Hor_Value_Slider* m_TandemDecSlider = nullptr;

    // 求解参数
    Fl_Float_Input* m_AoaStartInput = nullptr;
    Fl_Float_Input* m_AoaEndInput = nullptr;
    Fl_Int_Input* m_AoaNptsInput = nullptr;
    Fl_Int_Input* m_WakeItersInput = nullptr;
    Fl_Int_Input* m_CpuInput = nullptr;
    Fl_Check_Button* m_StabilityCheck = nullptr;
    Fl_Check_Button* m_StabRefineCheck = nullptr;

    // 右侧实时预览与校核
    AircraftPreviewWidget* m_Preview = nullptr;
    Fl_Multiline_Output* m_Readout = nullptr;
    Fl_Button* m_QuickModelBtn = nullptr;
    Fl_Button* m_SyncPromptBtn = nullptr;
};

// ===========================================================================
// 2. 螺旋桨正向设计面板
// ===========================================================================
class PropellerForwardPanel : public Fl_Group
{
public:
    PropellerForwardPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs );
    ~PropellerForwardPanel() override;

    std::string BuildForwardParamsJson( bool quick_model_only, bool generate_animation_only = false ) const;
    std::string BuildNaturalLanguageSummary() const;
    void ApplyPreset( int preset_idx );
    void ResetShapeSliders();
    void ResetSolverDefaults();
    void RefreshLiveCheck();
    void StopSpin();
    void SetPreview3D( bool enable_3d );
    void SetLastAnimation( const std::string& preview_bin, const std::string& mp4_path, const std::string& gif_path );
    void OpenAnimationPlayer();

private:
    void BuildUI();
    void UpdateControlStates();
    double GetDiameterMeters() const;
    double GetPitchMeters() const;
    void ToggleSpin();
    void OnSpinTick();

    static void ChangedCB( Fl_Widget*, void* data );
    static void DiamUnitCB( Fl_Widget*, void* data );
    static void PitchUnitCB( Fl_Widget*, void* data );
    static void PresetElectricCB( Fl_Widget*, void* data );
    static void PresetCompactCB( Fl_Widget*, void* data );
    static void PresetCoaxialCB( Fl_Widget*, void* data );
    static void ResetAllCB( Fl_Widget*, void* data );
    static void ResetShapeCB( Fl_Widget*, void* data );
    static void ResetSolverCB( Fl_Widget*, void* data );
    static void QuickModelCB( Fl_Widget*, void* data );
    static void GenAnimCB( Fl_Widget*, void* data );
    static void OpenAnimCB( Fl_Widget*, void* data );
    static void SyncPromptCB( Fl_Widget*, void* data );
    static void View3DCB( Fl_Widget*, void* data );
    static void View2DCB( Fl_Widget*, void* data );
    static void SpinCB( Fl_Widget*, void* data );
    static void WakeCB( Fl_Widget*, void* data );
    static void ResetViewCB( Fl_Widget*, void* data );
    static void SpinTimerCB( void* data );

    AIForwardCallbacks m_Cbs;
    Fl_Tabs* m_SubTabs = nullptr;

    // 基本参数
    Fl_Choice* m_PropTypeChoice = nullptr;
    Fl_Choice* m_RotorCfgChoice = nullptr;
    Fl_Float_Input* m_DiamInput = nullptr;
    Fl_Choice* m_DiamUnitChoice = nullptr;
    Fl_Float_Input* m_PitchInput = nullptr;
    Fl_Choice* m_PitchUnitChoice = nullptr;
    Fl_Int_Input* m_BladesInput = nullptr;
    Fl_Float_Input* m_CoaxSpacingInput = nullptr;
    Fl_Float_Input* m_RpmInput = nullptr;
    Fl_Float_Input* m_AltInput = nullptr;
    Fl_Float_Input* m_VinfInput = nullptr;
    Fl_Choice* m_MountPosChoice = nullptr;
    Fl_Choice* m_AirfoilChoice = nullptr;
    Fl_Input* m_NameInput = nullptr;
    Fl_Float_Input* m_TargetThrustInput = nullptr;
    Fl_Float_Input* m_TargetPowerInput = nullptr;

    int m_LastDiamUnit = 0;   // 0=mm, 1=in
    int m_LastPitchUnit = 0;  // 0=in, 1=mm

    // 14 项外形滑块（与 propeller_studio/shape_design.py 1:1 对齐）
    Fl_Hor_Value_Slider* m_ChordRoot = nullptr;
    Fl_Hor_Value_Slider* m_ChordMid = nullptr;
    Fl_Hor_Value_Slider* m_ChordTip = nullptr;
    Fl_Hor_Value_Slider* m_Precone = nullptr;
    Fl_Hor_Value_Slider* m_TwistRoot = nullptr;
    Fl_Hor_Value_Slider* m_TwistTip = nullptr;
    Fl_Hor_Value_Slider* m_ThickRoot = nullptr;
    Fl_Hor_Value_Slider* m_ThickTip = nullptr;
    Fl_Hor_Value_Slider* m_RakeRoot = nullptr;
    Fl_Hor_Value_Slider* m_RakeTip = nullptr;
    Fl_Hor_Value_Slider* m_SweepRoot = nullptr;
    Fl_Hor_Value_Slider* m_SweepTip = nullptr;
    Fl_Hor_Value_Slider* m_SkewRoot = nullptr;
    Fl_Hor_Value_Slider* m_SkewTip = nullptr;

    // 求解与网格参数
    Fl_Int_Input* m_RevsInput = nullptr;
    Fl_Int_Input* m_StepsInput = nullptr;
    Fl_Int_Input* m_WakeItersInput = nullptr;
    Fl_Int_Input* m_WakeNodesInput = nullptr;
    Fl_Int_Input* m_CpuInput = nullptr;
    Fl_Int_Input* m_TessUInput = nullptr;
    Fl_Int_Input* m_TessWInput = nullptr;

    // 右侧 3D/2D 实时预览、动画生成与校核
    Fl_Button* m_View3DBtn = nullptr;
    Fl_Button* m_View2DBtn = nullptr;
    Fl_Button* m_SpinBtn = nullptr;
    Fl_Check_Button* m_WakeCheck = nullptr;
    Fl_Button* m_ResetViewBtn = nullptr;
    PropellerPreviewWidget* m_Preview = nullptr;
    Fl_Multiline_Output* m_Readout = nullptr;
    Fl_Button* m_QuickModelBtn = nullptr;
    Fl_Button* m_GenAnimBtn = nullptr;
    Fl_Button* m_OpenAnimBtn = nullptr;
    Fl_Button* m_SyncPromptBtn = nullptr;

    bool m_Spinning = false;
    std::chrono::steady_clock::time_point m_LastSpinTime{};
    std::string m_LastAnimBin;
    std::string m_LastAnimMp4;
    std::string m_LastAnimGif;
};

// ===========================================================================
// 3. 翼型正向设计面板（1647 UIUC 库 + NACA4 + 几何修型/襟翼 + XFOIL/PARSEC）
// ===========================================================================
struct AirfoilLibEntry
{
    std::string name;
    std::string path;
    std::string family;
    std::string description;
    double thickness = 0.0;
    double camber = 0.0;
    bool valid = false;
};

class AirfoilForwardPanel : public Fl_Group
{
public:
    AirfoilForwardPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs );

    void EnsureLibraryLoaded();
    std::string BuildForwardParamsJson( bool quick_model_only ) const;
    std::string BuildNaturalLanguageSummary() const;
    void ResetModifications();
    void RefreshPreviewAndReadout();

private:
    void BuildUI();
    void LoadLibraryFromDisk();
    void PopulateBrowser();
    bool LoadSelectedAirfoil( const std::string& source, const std::string& name_or_code,
                              const std::string& file_path = "" );
    void ApplyModificationToPreview();
    bool HasActiveModification() const;

    static void FilterCB( Fl_Widget*, void* data );
    static void BrowserCB( Fl_Widget*, void* data );
    static void QuickChoiceCB( Fl_Widget*, void* data );
    static void GenNacaCB( Fl_Widget*, void* data );
    static void ChooseDatCB( Fl_Widget*, void* data );
    static void ModChangedCB( Fl_Widget*, void* data );
    static void ResetModCB( Fl_Widget*, void* data );
    static void CondChangedCB( Fl_Widget*, void* data );
    static void QuickModelCB( Fl_Widget*, void* data );
    static void SyncPromptCB( Fl_Widget*, void* data );

    AIForwardCallbacks m_Cbs;
    Fl_Tabs* m_SubTabs = nullptr;

    // 翼型库与选型
    Fl_Input* m_NacaInput = nullptr;
    Fl_Button* m_GenNacaBtn = nullptr;
    Fl_Choice* m_QuickAirfoilChoice = nullptr;
    Fl_Input* m_SearchInput = nullptr;
    Fl_Choice* m_FamilyChoice = nullptr;
    Fl_Float_Input* m_ThickMinInput = nullptr;
    Fl_Float_Input* m_ThickMaxInput = nullptr;
    Fl_Float_Input* m_CamberMinInput = nullptr;
    Fl_Float_Input* m_CamberMaxInput = nullptr;
    Fl_Button* m_FilterBtn = nullptr;
    Fl_Button* m_LoadDatBtn = nullptr;
    Fl_Hold_Browser* m_LibBrowser = nullptr;
    Fl_Box* m_LibStatusBox = nullptr;

    // 气动工况与 PARSEC-10 GA
    Fl_Choice* m_ModeChoice = nullptr;
    Fl_Float_Input* m_ReInput = nullptr;
    Fl_Float_Input* m_MachInput = nullptr;
    Fl_Float_Input* m_NcritInput = nullptr;
    Fl_Float_Input* m_AlphaDesignInput = nullptr;
    Fl_Float_Input* m_AlphaMinInput = nullptr;
    Fl_Float_Input* m_AlphaMaxInput = nullptr;
    Fl_Float_Input* m_AlphaStepInput = nullptr;
    Fl_Float_Input* m_WLdInput = nullptr;
    Fl_Float_Input* m_WClInput = nullptr;
    Fl_Float_Input* m_WCmInput = nullptr;
    Fl_Float_Input* m_OptThickInput = nullptr;
    Fl_Int_Input* m_OptPopInput = nullptr;
    Fl_Int_Input* m_OptGenInput = nullptr;

    // 几何修型与前后缘襟翼
    Fl_Hor_Value_Slider* m_CamberDelta = nullptr;
    Fl_Hor_Value_Slider* m_CamberXDelta = nullptr;
    Fl_Hor_Value_Slider* m_ThickDelta = nullptr;
    Fl_Hor_Value_Slider* m_ThickXDelta = nullptr;
    Fl_Check_Button* m_TeGapCheck = nullptr;
    Fl_Hor_Value_Slider* m_TeGapSlider = nullptr;
    Fl_Check_Button* m_LeRadCheck = nullptr;
    Fl_Hor_Value_Slider* m_LeRatioSlider = nullptr;
    Fl_Hor_Value_Slider* m_LeBlendSlider = nullptr;
    Fl_Check_Button* m_LeFlapCheck = nullptr;
    Fl_Hor_Value_Slider* m_LeFlapAngle = nullptr;
    Fl_Hor_Value_Slider* m_LeHingeX = nullptr;
    Fl_Check_Button* m_TeFlapCheck = nullptr;
    Fl_Hor_Value_Slider* m_TeFlapAngle = nullptr;
    Fl_Hor_Value_Slider* m_TeHingeX = nullptr;

    // 右侧等比例预览与几何属性
    AirfoilPreviewWidget* m_Preview = nullptr;
    Fl_Multiline_Output* m_Readout = nullptr;
    Fl_Button* m_QuickModelBtn = nullptr;
    Fl_Button* m_SyncPromptBtn = nullptr;

    // 状态与缓存
    bool m_LibraryLoaded = false;
    std::vector<AirfoilLibEntry> m_Library;
    std::vector<int> m_FilteredIndices;
    std::string m_CurrentSource = "naca4";   // "library" | "naca4" | "upload"
    std::string m_CurrentName = "NACA 2412";
    std::string m_CurrentNacaCode = "2412";
    std::string m_CurrentDatPath;
    std::vector<std::pair<double, double>> m_BasePoints;
    std::vector<std::pair<double, double>> m_ModPoints;
    std::vector<size_t> m_ModSplits;
    double m_BaseThick = 0.12;
    double m_BaseThickX = 0.30;
    double m_BaseCamber = 0.02;
    double m_BaseCamberX = 0.40;
    double m_BaseTeGap = 0.0;
    double m_ModThick = 0.12;
    double m_ModCamber = 0.02;
};

// ===========================================================================
// 三领域正向设计容器（由 AIDesignWindow 的“正向设计”标签页托管）
// ===========================================================================
class AIForwardHost : public Fl_Group
{
public:
    AIForwardHost( int X, int Y, int W, int H, AIForwardCallbacks cbs );

    void SetDomain( const std::string& domain );
    std::string ActiveForwardDomain() const { return m_Domain; }
    std::string BuildForwardParamsJson( bool quick_model_only, bool generate_animation_only = false ) const;
    std::string BuildAircraftForwardParamsJson( bool quick_model_only ) const;
    std::string BuildNaturalLanguageSummary() const;
    AircraftSnapParams GetAircraftSnapshot() const;
    void StopPropellerSpin();
    void SetPropellerAnimation( const std::string& preview_bin, const std::string& mp4_path, const std::string& gif_path );
    void OpenPropellerAnimationPlayer();

private:
    std::string m_Domain = "aircraft";
    AircraftForwardPanel* m_AircraftPanel = nullptr;
    PropellerForwardPanel* m_PropellerPanel = nullptr;
    AirfoilForwardPanel* m_AirfoilPanel = nullptr;
};

// ===========================================================================
// 4. 整机飞行器动稳定性与操纵性面板（原生 FLTK 内嵌，零网页弹窗）
// ===========================================================================
struct DynModeResult
{
    std::string key;
    std::string label;
    bool longitudinal = true;
    bool first_order = false;
    double omega_n = 0.0;
    double omega_d = 0.0;
    double sigma = 0.0;
    double zeta = 0.0;
    double freq_damped_hz = 0.0;
    double period_s = 0.0;
    double tau_s = 0.0;
    double t2_s = 0.0;
    bool stable = true;
    std::string source = "fast_empirical";
    std::string mil_level = "Level 1";
};

struct DynSamplePoint
{
    double t = 0.0;
    double theta_deg = 0.0;
    double phi_deg = 0.0;
    double psi_deg = 0.0;
    double alpha_deg = 0.0;
    double beta_deg = 0.0;
    double input_val = 0.0;
};

class AircraftDynamicsPanel : public Fl_Group
{
public:
    AircraftDynamicsPanel( int X, int Y, int W, int H, AIForwardCallbacks cbs );
    ~AircraftDynamicsPanel() override;

    void SyncFromAircraft( const AircraftSnapParams& snap, bool recompute_fast = true );
    void RunFastCompute();
    bool LoadFromUiFile( const std::string& path );
    std::string BuildDynamicsParamsJson() const;
    void StopAnimation();
    void SetVisualView( int view_mode ); // 0 = 3D attitude, 1 = s-plane poles

private:
    void BuildUI();
    void UpdateControlStates();
    void SimulateSamplesFromCurrentModes();
    void RefreshTableAndInfo();
    void UpdateFrameAtTime( double t_s );
    void ExportCsvFile();
    void ExportMdFile();
    void ResetPlayback();
    void TogglePlay();
    void OnTimerTick();

    static void ChangedCB( Fl_Widget*, void* data );
    static void FastRefreshCB( Fl_Widget*, void* data );
    static void HfSolveCB( Fl_Widget*, void* data );
    static void ExportCsvCB( Fl_Widget*, void* data );
    static void ExportMdCB( Fl_Widget*, void* data );
    static void ModeBrowserCB( Fl_Widget*, void* data );
    static void View3DCB( Fl_Widget*, void* data );
    static void ViewSPlaneCB( Fl_Widget*, void* data );
    static void PlayCB( Fl_Widget*, void* data );
    static void ResetCB( Fl_Widget*, void* data );
    static void TimeSliderCB( Fl_Widget*, void* data );
    static void TimerCB( void* data );

    AIForwardCallbacks m_Cbs;
    AircraftSnapParams m_Snap;

    // 左侧参数与操作
    Fl_Choice* m_ModeChoice = nullptr;       // 0=受迫扰动, 1=自由模态演示
    Fl_Choice* m_DistTypeChoice = nullptr;   // 5种扰动
    Fl_Float_Input* m_DistAmpInput = nullptr;
    Fl_Float_Input* m_DistWidthInput = nullptr;
    Fl_Float_Input* m_DistSimInput = nullptr;
    Fl_Choice* m_ModalChoice = nullptr;      // 5个模态
    Fl_Float_Input* m_ModalAmpInput = nullptr;
    Fl_Choice* m_SpeedChoice = nullptr;      // 0.5x / 1.0x / 2.0x
    Fl_Check_Button* m_ManualInertiaCheck = nullptr;
    Fl_Float_Input* m_IxInput = nullptr;
    Fl_Float_Input* m_IyInput = nullptr;
    Fl_Float_Input* m_IzInput = nullptr;
    Fl_Button* m_FastRefreshBtn = nullptr;
    Fl_Button* m_HfSolveBtn = nullptr;
    Fl_Button* m_ExportCsvBtn = nullptr;
    Fl_Button* m_ExportMdBtn = nullptr;
    Fl_Multiline_Output* m_InfoBox = nullptr;

    // 中部：五模态表 + 时域响应曲线
    Fl_Hold_Browser* m_ModesBrowser = nullptr;
    DynamicsCurveWidget* m_CurveWidget = nullptr;

    // 右侧：3D 姿态 / s 平面图切换 + 播放控制 + 实时遥测
    Fl_Button* m_View3DBtn = nullptr;
    Fl_Button* m_ViewSPlaneBtn = nullptr;
    AircraftAttitudeWidget* m_VisualWidget = nullptr;
    Fl_Button* m_PlayBtn = nullptr;
    Fl_Button* m_ResetBtn = nullptr;
    Fl_Hor_Value_Slider* m_TimeSlider = nullptr;
    Fl_Multiline_Output* m_AttitudeReadout = nullptr;

    // 计算结果缓存
    bool m_HighFidelityLoaded = false;
    std::string m_SolverLabel = "参数化工程近似（快速估算）";
    double m_SmPct = 10.0;
    std::string m_SmLabel = "稳定";
    double m_Ix = 10.0, m_Iy = 6.0, m_Iz = 14.0;
    double m_EffE = 0.40, m_EffA = 1.50, m_EffR = 0.80;
    double m_AlphaTrim = 3.0;
    std::string m_VspDerivSummary;
    std::vector<DynModeResult> m_Modes;
    std::vector<DynSamplePoint> m_Samples;

    // 播放状态
    bool m_Playing = false;
    std::chrono::steady_clock::time_point m_LastTickTime{};
    double m_CurrentTime = 0.0;
    double m_SimDuration = 10.0;
    int m_VisualMode = 0; // 0=3D, 1=s-plane
};

#endif // AI_FORWARD_PANELS_H
