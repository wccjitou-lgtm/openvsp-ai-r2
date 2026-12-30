#ifndef VSP_GUI_STARTUP_OPTIONS_H
#define VSP_GUI_STARTUP_OPTIONS_H

#include <cstring>

struct GuiStartupOptions
{
    bool no_update_check = false;
    bool no_preferences = false;
};

inline bool IsGuiStartupOption(const char* argument)
{
    return argument && (std::strcmp(argument, "-no-update-check") == 0 ||
                        std::strcmp(argument, "-no-preferences") == 0);
}

inline GuiStartupOptions ParseGuiStartupOptions(int argc, const char* const* argv)
{
    GuiStartupOptions options;
    for (int i = 1; argv && i < argc; ++i)
    {
        if (!argv[i])
            continue;
        options.no_update_check |= std::strcmp(argv[i], "-no-update-check") == 0;
        options.no_preferences |= std::strcmp(argv[i], "-no-preferences") == 0;
    }
    return options;
}
#endif
