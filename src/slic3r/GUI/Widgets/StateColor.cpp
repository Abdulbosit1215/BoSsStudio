#include "StateColor.hpp"
#include <wx/gdicmn.h>

static bool gDarkMode = false;

static bool operator<(wxColour const &l, wxColour const &r) { return l.GetRGBA() < r.GetRGBA(); }

// BoSs Studio: Smoked Obsidian & Brushed Titanium Dark Palette
// Note: Primary buttons draw WhiteFixed (#FFFFFF) text over BrandBlue/BrandGreen,
// so BrandBlue/BrandGreen use machined dark-titanium steel (#3A4354) for >= 7.5:1 WCAG AAA legibility.
static std::map<wxColour, wxColour> gDarkColors{
    {ThemeColor::BrandGreen,  "#3A4354"},/*machined titanium steel (high contrast with WhiteFixed text)*/
    {ThemeColor::BrandGreenPressed, "#2B3240"},
    {ThemeColor::BrandGreenHovered, "#4B566B"},
    // Neutral smoked-titanium primary action (no QIDI stock blue, no purple)
    {ThemeColor::BrandBlue,  "#384152"},/*brushed gunmetal titanium*/
    {ThemeColor::BrandBlueHovered, "#495469"},
    {ThemeColor::BrandBluePressed, "#2A313E"},

    {ThemeColor::Warning,     "#FBBF24"},/*functional hardware amber*/
    {ThemeColor::Danger,      "#E55353"},/*functional hardware red*/
    {ThemeColor::Link,        "#E7F1FE"},/*crisp titanium white link*/
    {ThemeColor::TextPrimary, "#F1F4F9"},/*crisp white*/
    {"#2C2C2E", "#CBD1DC"},
    {"#E5E7EB", "#2A2F3A"},/*1px hairline border*/
    {ThemeColor::TextMuted,   "#949CAD"},/*muted titanium*/
    {ThemeColor::TextMutedBright, "#C0C6D4"},
    {"#ACACAC", "#464C5A"},
    {ThemeColor::Grey300,     "#222732"},/*elevated glass-tone surface*/
    {ThemeColor::Grey350,     "#1C2029"},
    {ThemeColor::TextSecondary, "#E2E6EE"},
    {ThemeColor::TextDisabled,  "#555C69"},
    {ThemeColor::White,       "#12151B"},/*primary panel surface*/
    {ThemeColor::Grey200,     "#171B23"},/*card / section surface*/
    {ThemeColor::Grey250,     "#151820"},
    {"#3B4446", "#101319"},/*topbar / deep chrome*/
    {ThemeColor::Grey400,     "#313745"},
    {ThemeColor::LightBlue,  "#1E232E"},/*subtle titanium selection tint*/
    {"#DBFDD5", "#1C222B"},
    {"#000000", "#FFFFFE"},
    {"#F4F4F4", "#181C24"},
    {"#F7F7F7", "#14171E"},
    {"#DBDBDB", "#2C323E"},
    {"#323A3C", "#E7EBF2"},
    {"#6B6B6A", "#9FA7B6"},
    {"#303A3C", "#E3E7EF"},
    {"#FEFFFF", "#08090C"},/*deep obsidian viewport ground*/
    {ThemeColor::Grey450,     "#13161D"},
    {"#363636", "#B6BDCB"},
    {"#F0F0F1", "#202530"},
    {ThemeColor::Grey500,     "#3A404F"},
    {"#D7E8DE", "#1B2029"},
    {"#2B3436", "#838B9A"},
    {"#ABABAB", "#A6AEBC"},
    {"#D9D9D9", "#161A22"},
    {"#EBF9F0", "#1E232D"},
    {"#DBFDE7", "#1A1F28"},
    {"#ADADAD", "#CDD3DF"},
    //y
    {"#e0ffff", "#9EA7B8"},
    {"#afeeff", "#D4DAE6"},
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
