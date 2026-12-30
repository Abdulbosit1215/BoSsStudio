// BoSs Studio Left Navigation — Local-First, Zero QIDI Login
var NowMenu = '';

function OnInit() {
  if (typeof TranslatePage === 'function') {
    try { TranslatePage(); } catch (e) {}
  }
  GotoMenu('home');
}

function HandleStudio(pVal) {
  if (!pVal || !pVal['command']) return;
  var strCmd = pVal['command'];
  if (strCmd === 'homepage_leftmenu_clicked') {
    var NewMenu = pVal['menu'];
    if (NewMenu === 'online') NewMenu = 'marketplaces';
    if (NewMenu === 'makerlab') NewMenu = 'tools';
    if (NewMenu === 'manual') NewMenu = 'guides';
    GotoMenu(NewMenu || 'home');
  }
  // Ignore cloud login / plugin nag / makerlab tag messages cleanly
}

function GotoMenu(strMenu) {
  if (!strMenu) strMenu = 'home';
  if (strMenu === 'online') strMenu = 'marketplaces';
  if (strMenu === 'makerlab') strMenu = 'tools';
  if (strMenu === 'manual') strMenu = 'guides';

  if (NowMenu === strMenu) return;
  NowMenu = strMenu;

  var menuList = $('.BtnItem[menu]');
  menuList.removeClass('BtnItemSelected');
  $('.BtnItem[menu="' + strMenu + '"]').addClass('BtnItemSelected');

  var tSend = {
    sequence_id: Math.round(new Date() / 1000),
    command: 'homepage_leftmenu_clicked',
    menu: strMenu,
    refresh: 0
  };
  SendWXMessage(JSON.stringify(tSend));
}

function OpenNativeDeviceTab() {
  SendWXMessage(JSON.stringify({
    sequence_id: Math.round(new Date() / 1000),
    command: 'boss_open_device_tab'
  }));
}

function LaunchBossPowerSuite() {
  SendWXMessage(JSON.stringify({
    sequence_id: Math.round(new Date() / 1000),
    command: 'boss_launch_power_suite'
  }));
}

var m_LeftMini = false;
function ChangeLeftWidth() {
  m_LeftMini = !m_LeftMini;
  var tSend = {
    sequence_id: Math.round(new Date() / 1000),
    command: 'homepage_leftmenu_collapse',
    collapse: m_LeftMini ? 1 : 0
  };
  SendWXMessage(JSON.stringify(tSend));
}
