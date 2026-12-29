#include "StateColor.hpp"
#include <wx/gdicmn.h>

static bool gDarkMode = false;

static bool operator<(wxColour const &l, wxColour const &r) { return l.GetRGBA() < r.GetRGBA(); }

// BoSs Studio: Deeper Obsidian Carbon Dark Palette (Light -> Dark color mapping)
static std::map<wxColour, wxColour> gDarkColors{
    {ThemeColor::BrandGreen,  "#00C896"},/*BoSs accent green*/
    {ThemeColor::BrandGreenPressed, "#00A37A"},
    {ThemeColor::BrandGreenHovered, "#1FE0B0"},
    // BoSs electric blue/cyan accent
    {ThemeColor::BrandBlue,  "#2F80FF"},/*blue*/
    {ThemeColor::BrandBlueHovered, "#5CA1FF"},
    {ThemeColor::BrandBluePressed, "#1A60D6"},

    {ThemeColor::Warning,     "#F59E0B"},
    {ThemeColor::Danger,      "#EF4444"},/*red*/
    {ThemeColor::Link,        "#38BDF8"},/*cyan link*/
    {ThemeColor::TextPrimary, "#F3F5F9"},/*crisp white*/
    {"#2C2C2E", "#CBD2E0"},
    {"#E5E7EB", "#262B38"},/*border*/
    {ThemeColor::TextMuted,   "#8B94A8"},/*muted slate*/
    {ThemeColor::TextMutedBright, "#B4BCD0"},
    {"#ACACAC", "#42495C"},
    {ThemeColor::Grey300,     "#2A2F3E"},/*elevated surface*/
    {ThemeColor::Grey350,     "#222735"},
    {ThemeColor::TextSecondary, "#E2E8F0"},
    {ThemeColor::TextDisabled,  "#525A6E"},
    {ThemeColor::White,       "#151821"},/*panel surface*/
    {ThemeColor::Grey200,     "#1C202B"},/*card surface*/
    {ThemeColor::Grey250,     "#1A1E28"},
    {"#3B4446", "#161A24"},
    {ThemeColor::Grey400,     "#363D50"},
    {"#DBFDD5", "#1F2633"},
    {"#000000", "#FFFFFE"},
    {"#F4F4F4", "#1B1F2A"},
    {"#F7F7F7", "#171B24"},
    {"#DBDBDB", "#2D3344"},
    {ThemeColor::LightBlue,  "#142333"},
    {"#323A3C", "#E4E8F0"},
    {"#6B6B6A", "#A8B0C2"},
    {"#303A3C", "#E2E6EE"},
    {"#FEFFFF", "#0F1116"},/*deep carbon window bg*/
    {ThemeColor::Grey450,     "#181B23"},
    {"#363636", "#B0B8C8"},
    {"#F0F0F1", "#252A36"},
    {ThemeColor::Grey500,     "#383F52"},
    {"#D7E8DE", "#122624"},
    {"#2B3436", "#7E879B"},
    {"#ABABAB", "#A0A8B8"},
    {"#D9D9D9", "#191D27"},
    {"#EBF9F0", "#132E29"},
    {"#DBFDE7", "#102823"},
    {"#ADADAD", "#C8D0DE"},
    //y
    {"#e0ffff", "#0088CC"},
    {"#afeeff", "#2F80FF"},
};

std::map<wxColour, wxColour> const & StateColor::GetDarkMap() 
{
    return gDarkColors;
}

void StateColor::SetDarkMode(bool dark) { gDarkMode = dark; }

inline wxColour darkModeColorFor2(wxColour const &color)
{
    if (!gDarkMode)
        return color;
    auto iter = gDarkColors.find(color);
    if (iter != gDarkColors.end()) return iter->second;
    return color;
}

std::map<wxColour, wxColour> revert(std::map<wxColour, wxColour> const & map)
{
    std::map<wxColour, wxColour> map2;
    for (auto &p : map) map2.emplace(p.second, p.first);
    return map2;
}

wxColour StateColor::lightModeColorFor(wxColour const &color)
{
    static std::map<wxColour, wxColour> gLightColors = revert(gDarkColors);
    auto iter = gLightColors.find(color);
    if (iter != gLightColors.end()) return iter->second;
    return color;
}

wxColour StateColor::darkModeColorFor(wxColour const &color) { return darkModeColorFor2(color); }

wxColour StateColor::themed_surface_f8(bool app_is_dark)
{
    if (!app_is_dark)
        return WXCOLOUR_GREY200;
    auto it = gDarkColors.find(WXCOLOUR_GREY200);
    if (it != gDarkColors.end())
        return it->second;
    return wxColour(54, 54, 60);
}

StateColor::StateColor(wxColour const &color) { append(color, 0); }

StateColor::StateColor(wxString const &color) { append(color, 0); }

StateColor::StateColor(unsigned long color) { append(color, 0); }

void StateColor::append(wxColour const & color, int states)
{
    statesList_.push_back(states);
    colors_.push_back(color);
}

void StateColor::append(wxString const & color, int states)
{
    wxColour c1(color);
    append(c1, states);
}

void StateColor::append(unsigned long color, int states)
{
    if ((color & 0xff000000) == 0)
        color |= 0xff000000;
    wxColour cl; cl.SetRGBA(color & 0xff00ff00 | ((color & 0xff) << 16) | ((color >> 16) & 0xff));
    append(cl, states);
}

void StateColor::clear()
{
    statesList_.clear();
    colors_.clear();
}

int StateColor::states() const
{
    int states = 0;
    for (auto s : statesList_) states |= s;
    states = (states & 0xffff) | (states >> 16);
    if (takeFocusedAsHovered_ && (states & Hovered))
        states |= Focused;
    return states;
}

wxColour StateColor::defaultColor() {
    return colorForStates(0);
}

wxColour StateColor::colorForStates(int states)
{
    bool focused = takeFocusedAsHovered_ && (states & Focused);
    for (int i = 0; i < statesList_.size(); ++i) {
        int s = statesList_[i];
        int on = s & 0xffff;
        int off = s >> 16;
        if ((on & states) == on && (off & ~states) == off) {
            return darkModeColorFor2(colors_[i]);
        }
        if (focused && (on & Hovered)) {
            on |= Focused;
            on &= ~Hovered;
            if ((on & states) == on && (off & ~states) == off) {
                return darkModeColorFor2(colors_[i]);
            }
        }
    }
    return wxColour(0, 0, 0, 0);
}

wxColour StateColor::colorForStatesNoDark(int states)
{
    bool focused = takeFocusedAsHovered_ && (states & Focused);
    for (int i = 0; i < statesList_.size(); ++i) {
        int s = statesList_[i];
        int on = s & 0xffff;
        int off = s >> 16;
        if ((on & states) == on && (off & ~states) == off) {
            return colors_[i];
        }
        if (focused && (on & Hovered)) {
            on |= Focused;
            on &= ~Hovered;
            if ((on & states) == on && (off & ~states) == off) {
                return colors_[i];
            }
        }
    }
    return wxColour(0, 0, 0, 0);
}

int StateColor::colorIndexForStates(int states)
{
    for (int i = 0; i < statesList_.size(); ++i) {
        int s   = statesList_[i];
        int on  = s & 0xffff;
        int off = s >> 16;
        if ((on & states) == on && (off & ~states) == off) { return i; }
    }
    return -1;
}

bool StateColor::setColorForStates(wxColour const &color, int states)
{
    for (int i = 0; i < statesList_.size(); ++i) {
        if (statesList_[i] == states) {
            colors_[i] = color;
            return true;
        }
    }
    return false;
}

void StateColor::setTakeFocusedAsHovered(bool set) { takeFocusedAsHovered_ = set; }

StateColor StateColor::createButtonStyleGray()
{
    return StateColor(std::pair<wxColour, int>(wxColour(206, 206, 206), StateColor::Pressed),
        std::pair<wxColour, int>(*wxWHITE, StateColor::Focused),
        std::pair<wxColour, int>(wxColour(238, 238, 238), StateColor::Hovered),
        std::pair<wxColour, int>(*wxWHITE, StateColor::Normal));
}
