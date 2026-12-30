#include "GuiStartupOptions.h"
#include <iostream>

int main()
{
    int failures = 0;
    const auto check = [&](bool condition, const char* message) {
        if (!condition)
        {
            std::cerr << "FAIL: " << message << '\n';
            ++failures;
        }
    };
    const char* plain[] = {"vsp", "model.vsp3"};
    auto options = ParseGuiStartupOptions(2, plain);
    check(!options.no_update_check && !options.no_preferences, "normal behavior unchanged");
    const char* isolated[] = {"vsp", "-no-update-check", "-no-preferences", "model.vsp3"};
    options = ParseGuiStartupOptions(4, isolated);
    check(options.no_update_check && options.no_preferences, "explicit isolated GUI startup");
    const char* offline[] = {"vsp", "-no-update-check"};
    options = ParseGuiStartupOptions(2, offline);
    check(options.no_update_check && !options.no_preferences, "offline shortcut preserves preferences");
    check(!IsGuiStartupOption("-no-update-check.vsp3") && !IsGuiStartupOption(nullptr),
          "do not consume filenames or null arguments");
    check(IsGuiStartupOption("-no-update-check") && IsGuiStartupOption("-no-preferences"),
          "batch parser recognizes the same GUI-only flags");
    return failures ? 1 : 0;
}
