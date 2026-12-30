#include "StateColor.hpp"
#include <wx/gdicmn.h>

static bool gDarkMode = false;

static bool operator<(wxColour const &l, wxColour const &r) { return l.GetRGBA() < r.GetRGBA(); }

// BoSs Studio Graphite: Flat neutral graphite dark palette with silver primary actions.
// Light mode tokens remain untouched; dark text (#151619) on silver buttons is enforced in Button/SideButton.
static std::map<wxColour, wxColour> gDarkColors{
    {ThemeColor::BrandGreen,        "#D1D5DB"},/*primary action background (silver)*/
    {ThemeColor::BrandGreenPressed, "#B8BEC7"},/*primary action pressed*/
    {ThemeColor::BrandGreenHovered, "#F1F3F5"},/*primary action hover*/
    {ThemeColor::BrandBlue,         "#D1D5DB"},/*primary action background, including Slice plate*/
    {ThemeColor::BrandBlueHovered,  "#F1F3F5"},/*primary action hover*/
    {ThemeColor::BrandBluePressed,  "#B8BEC7"},/*primary action pressed*/

    {ThemeColor::Warning,     "#F59E0B"},/*functional warning*/
    {ThemeColor::Danger,      "#EF4444"},/*functional error / danger*/
    {ThemeColor::Link,        "#D1D5DB"},/*silver link*/
    {ThemeColor::TextPrimary, "#E8EAED"},/*primary text and active icons*/
    {"#2C2C2E", "#D1D5DB"},
    {"#E5E7EB", "#36393F"},/*borders and dividers*/
    {ThemeColor::TextMuted,   "#9CA3AF"},/*secondary text and inactive icons*/
    {ThemeColor::TextMutedBright, "#D1D5DB"},
    {"#ACACAC", "#6B7280"},
    {ThemeColor::Grey300,     "#292C31"},/*input and dropdown backgrounds*/
    {ThemeColor::Grey350,     "#202226"},/*menus and toolbars*/
    {ThemeColor::TextSecondary, "#E8EAED"},
    {ThemeColor::TextDisabled,  "#6B7280"},
    {ThemeColor::White,       "#1C1E22"},/*sidebar and panels*/
    {ThemeColor::Grey200,     "#202226"},/*menus and toolbars*/
    {ThemeColor::Grey250,     "#1C1E22"},/*sidebar and panels*/
    {"#3B4446", "#151619"},/*window background and title bar*/
    {ThemeColor::Grey400,     "#36393F"},/*borders and dividers*/
    {ThemeColor::LightBlue,   "#3D424A"},/*active tab and selected control background*/
    {"#DBFDD5", "#3D424A"},
    {"#000000", "#E8EAED"},
    {"#F4F4F4", "#202226"},
    {"#F7F7F7", "#1C1E22"},
    {"#DBDBDB", "#36393F"},
    {"#323A3C", "#E8EAED"},
    {"#6B6B6A", "#9CA3AF"},
    {"#303A3C", "#E8EAED"},
    {"#FEFFFF", "#151619"},/*window background*/
    {ThemeColor::Grey450,     "#36393F"},
    {"#363636", "#9CA3AF"},
    {"#F0F0F1", "#292C31"},
    {ThemeColor::Grey500,     "#4B5058"},
    {"#D7E8DE", "#292C31"},
    {"#2B3436", "#9CA3AF"},
    {"#ABABAB", "#9CA3AF"},
    {"#D9D9D9", "#292C31"},
    {"#EBF9F0", "#292C31"},
    {"#DBFDE7", "#292C31"},
    {"#ADADAD", "#9CA3AF"},
    //y
    {"#e0ffff", "#9CA3AF"},
    {"#afeeff", "#D1D5DB"},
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
