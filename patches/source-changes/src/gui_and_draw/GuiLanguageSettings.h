#ifndef GUI_LANGUAGE_SETTINGS_H
#define GUI_LANGUAGE_SETTINGS_H

#include "LocalizationMgr.h"

class Fl_Preferences;

vsp::l10n::Language ReadPreferredLanguage( Fl_Preferences& app );
void WritePreferredLanguage( Fl_Preferences& app,
                             vsp::l10n::Language language );

vsp::l10n::Language GetPreferredLanguage();
void SetPreferredLanguage( vsp::l10n::Language language );
void SetOpenVSPLanguageEnvironment( vsp::l10n::Language language );
void InitializeGuiLocalization();
bool LoadBundledGuiFonts();
void ConfigureGuiFonts();
void ConfigureGuiDialogLabels();

#endif
