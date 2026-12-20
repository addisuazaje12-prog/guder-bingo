<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<meta name="theme-color" content="#101426">
<title>Guder Bingo | ጉደር ቢንጎ</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{
--bg:#101426;--panel:#1b2340;--panel2:#252f50;--gold:#f5bd42;
--green:#16b86a;--red:#e64b4b;--text:#f7f8fc;--muted:#b5bfd2;--line:#394766
}
*{box-sizing:border-box}
html{min-height:100%;scroll-behavior:smooth}
body{
margin:0;padding:10px 10px calc(100px + env(safe-area-inset-bottom));
background:#a17db4;color:white;font-family:Arial,Helvetica,sans-serif;min-height:100vh
}
.wrap{max-width:980px;margin:auto}
.top{text-align:center;padding:8px 4px}
.logo{font-size:30px;font-weight:900;color:#ffb900}
.sub,.small{color:var(--muted);font-size:12px;line-height:1.6}
.balance{background:white;color:#242033;border-radius:12px;padding:12px;text-align:center;margin:9px 0}
.balance strong{display:block;color:#159b37;font-size:24px;margin-top:4px}
.welcome{
background:#2c1d3b;border:0;border-radius:19px;margin:18vh auto 12px;
padding:28px 20px;text-align:center;max-width:560px;min-height:52vh;
display:flex;flex-direction:column;justify-content:center;align-items:center
}
.welcome h2{font-size:27px;color:#ffb900;margin:0 0 10px}
.welcome-greeting{color:#16b86a;font-size:18px;font-weight:800;margin:6px 0 14px;line-height:1.6}
.welcome-am{font-size:16px;line-height:1.85;font-weight:700}
button{
border:0;border-radius:10px;padding:12px 9px;font-weight:800;font-size:13px;
cursor:pointer;background:var(--gold);color:#182033;touch-action:manipulation;
-webkit-tap-highlight-color:rgba(255,255,255,0.25)
}
button.secondary{background:var(--panel2);color:white;border:1px solid var(--line)}
button.danger{background:var(--red);color:white}
button:disabled{opacity:.38;cursor:not-allowed}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:13px;margin:11px 0}
h2{font-size:18px;color:var(--gold);margin:0 0 11px}
h3{font-size:14px;margin:13px 0 8px}
.hidden{display:none!important}
.status{background:#26314e;border-radius:9px;padding:10px;margin:8px 0;font-size:13px;line-height:1.55}
.telebirr-number-green{
display:inline-block;margin:6px 0 8px;padding:6px 12px;background:#10291e;
border:1px solid var(--green);border-radius:8px;color:#16b86a;font-size:18px;
font-weight:900;letter-spacing:1px;user-select:all;-webkit-user-select:all;cursor:pointer
}
.copy-feedback{display:inline-block;margin-left:8px;color:#16b86a;font-size:12px;font-weight:800}
.good{border-left:4px solid var(--green)}
.bad{border-left:4px solid var(--red)}
.row{display:flex;gap:8px;flex-wrap:wrap}
.row>div{flex:1;min-width:0}
.metric{background:var(--panel2);padding:9px;border-radius:9px;font-size:12px}
.metric b{display:block;color:var(--gold);font-size:16px;margin-top:4px}
.board-stats-bar{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:5px;margin-bottom:8px}
.board-stat{background:white;color:#242033;border-radius:9px;padding:7px 4px;text-align:center;border:1px solid #d8cde0;min-width:0}
.board-stat span{
display:block;font-size:10px;font-weight:800;color:#5a466b;line-height:1.25;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis
}
.board-stat b{
display:block;font-size:12px;font-weight:900;color:#6b21a8;margin-top:3px;line-height:1.2;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis
}
.cartelas{
display:grid;grid-template-columns:repeat(10,minmax(0,1fr));gap:4px;
max-height:45vh;overflow:auto;padding:6px;background:#805c96;border-radius:12px
}
.cartela{padding:12px 2px;border-radius:7px;font-size:13px;background:#f28a00;color:white}
.cartela.taken{background:#596579;color:#e0e5ed}
.cartela.mine{background:#19b72c;color:white}
.bingo-head,.bingo-board{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:4px}
.bingo-head div{background:#ffb900;color:#182033;text-align:center;font-weight:900;padding:8px;border-radius:6px}
.bingo-cell{background:white;color:#222;border-radius:6px;text-align:center;padding:8px 1px;font-weight:800;font-size:12px}
.bingo-cell.called{background:#19b72c;color:white}
.current{text-align:center;color:#ffbf36;background:#2c1d3b;border-radius:9px;font-size:25px;font-weight:900;padding:10px}
#myCard.playing-cartela{
min-height:360px;display:flex;flex-direction:column;justify-content:space-between;
padding:14px 12px;background:#26314e;border:2px solid var(--line);border-radius:12px
}
.playing-card-title{
display:flex;align-items:center;justify-content:center;gap:8px;
text-align:center;font-size:18px;font-weight:900;margin-bottom:10px;color:white
}
.bingo-red{color:#e64b4b;font-weight:1000;letter-spacing:2px}
.card-letters{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-top:6px}
.card-letters div{
background:#ffb900;color:#182033;text-align:center;font-weight:900;
padding:8px 2px;border-radius:6px;font-size:13px
}
.card{display:grid;grid-template-columns:repeat(5,1fr);gap:6px;margin-top:6px;flex:1}
.card div{
background:white;color:#222;text-align:center;padding:16px 2px;min-height:54px;
display:flex;align-items:center;justify-content:center;border-radius:7px;font-size:15px;font-weight:800
}
.card .free{background:#ffb900;color:#172033;font-size:12px;font-weight:900}
.card .hit{background:#19b72c;color:white}
input,textarea{
width:100%;padding:11px;border-radius:8px;border:1px solid var(--line);
background:#111a30;color:white;margin:6px 0 10px;font-size:15px
}
label{font-size:12px;color:var(--muted)}
.list-item{padding:9px;border-bottom:1px solid var(--line);font-size:12px;line-height:1.5}
.full{width:100%}
.nav{
position:fixed !important;z-index:2147483647 !important;left:50% !important;
transform:translateX(-50%) !important;bottom:calc(9px + env(safe-area-inset-bottom)) !important;
width:calc(100% - 24px);max-width:980px;display:flex;gap:3px;margin:0;padding:5px;
background:#2c1d3b;border-radius:12px;box-shadow:0 3px 12px #0007;
pointer-events:auto !important;isolation:isolate
}
.nav button{
flex:1;min-width:0;padding:11px 3px;font-size:11px;white-space:normal;
background:transparent;color:white;position:relative;z-index:2;
pointer-events:auto !important;touch-action:manipulation !important
}
.nav button:active,.nav button.active-tab{background:#59416d}
#home{display:none!important}
#play{background:transparent;border:0;padding:0;margin:0}
#play>h2,#gameStatus{display:none}
#play .row{background:white;color:#242033;border-radius:12px;padding:10px 5px;margin-bottom:12px}
#play .metric{background:transparent;color:#333;text-align:center;padding:0;font-size:11px}
#play .metric b{font-size:15px;color:#713a91}
#play h3{color:white}
#selectionMessage{background:#d9002d;color:white;text-align:center;font-weight:800}
#lowBalance{background:#2c1d3b;border:2px solid #ffb900;color:#ffbf36;text-align:center;font-weight:900}
#claimButton{background:#ffb900;color:#171021;margin-top:10px}
.audio-controls{display:flex;gap:8px;margin:10px 0}
.audio-controls button{flex:1}
.audio-hint{
background:#2c1d3b;color:#ffbf36;text-align:center;padding:9px;
border-radius:8px;font-size:12px;font-weight:800
}
body.phase-open #calledBoard,
body.phase-open .bingo-head,
body.phase-open .board-stats-bar,
body.phase-open #lastCall,
body.phase-open #myCard,
body.phase-open #claimButton,
body.phase-open #claimHint,
body.phase-open #recentWinners{display:none}
body.phase-running #play .cartelas{display:none}
body.phase-running #play .selection-heading,
body.phase-running #play #selectionMessage{display:none}
body.phase-running #play .live-layout{display:grid;grid-template-columns:1fr 1fr;gap:12px}
body.phase-running #play .live-layout>div{min-width:0}
table{width:100%;border-collapse:collapse;font-size:11px;min-width:600px}
th,td{padding:8px 6px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--gold);background:#202b49;position:sticky;top:0}
.table-wrap{overflow:auto;max-width:100%;border:1px solid var(--line);border-radius:8px}
.winner-screen{
position:fixed;inset:0;background:rgba(5,9,20,.96);z-index:1000;
display:flex;align-items:center;justify-content:center;padding:15px
}
.winner-box{
width:min(560px,100%);background:var(--panel);border:2px solid var(--gold);
border-radius:18px;padding:18px;text-align:center
}
.winner-title{font-size:34px;color:var(--gold);font-weight:1000}
.winner-name{font-size:22px;color:var(--green);font-weight:900;margin:8px}
.winner-timer{color:var(--muted);font-size:13px;margin-top:12px}
footer{text-align:center;color:var(--muted);font-size:11px;padding:18px}
@media(max-width:560px){
body.phase-running #play .live-layout{grid-template-columns:1fr}
.board-stats-bar{gap:3px}
.board-stat{padding:6px 2px}
.board-stat span{font-size:9px}
.board-stat b{font-size:11px}
#play .cartela{font-size:11px;padding:10px 1px}
.nav button{font-size:10px;padding:10px 2px}
#myCard.playing-cartela{min-height:390px}
.card div{padding:16px 2px;min-height:56px;font-size:15px}
}
</style>
</head>
<body>
<div class="wrap">
<header class="top">
<div class="logo">🎱 GUDER BINGO</div>
<div class="sub">ጉደር ቢንጎ</div>
<div class="sub" id="playerName">Welcome | እንኳን ደህና መጡ</div>
</header>
<div id="globalNotice" class="status hidden"></div>
<section class="welcome" id="welcomePanel">
<h2>Guder Bingo | ጉደር ቢንጎ</h2>
<p class="welcome-greeting">እንኳን ወደ ጉደር ቢንጎ በሰላም መጡ!</p>
<div class="welcome-am">
<p>ጨዋታ ለመጀመር በቴሌግራም ቦቱ የሜሴጅ መጻፊያ ላይ /start ይጻፉ። Deposit የሚለውን በመንካት ገንዘብ ያስገቡ።</p>
</div>
<button type="button" id="welcomeStartBtn" class="full">▶ Start Game | ጨዋታ ጀምር</button>
<div class="small" style="margin-top:9px">
Everyone can watch the live game. A wallet balance is required only to select a cartela. | ሁሉም ሰው ጨዋታውን መመልከት ይችላል። ካርቴላ ለመምረጥ ብቻ በቂ ሂሳብ ያስፈልጋል።
</div>
</section>
<div class="balance">
WALLET BALANCE | የኪስ ቦርሳ ሂሳብ
<strong id="balance">0.00 ETB</strong>
</div>
<nav class="nav" id="bottomNav">
<button type="button" id="navGameBtn" data-page="play">🎮 Game | ጨዋታ</button>
<button type="button" id="navHistoryBtn" data-page="history">🏆 History | ታሪክ</button>
<button type="button" id="navInviteBtn" data-action="invite">👥 Invite | ጋብዝ</button>
<button type="button" id="navWalletBtn" data-page="wallet">💳 Wallet | ሂሳብ</button>
<button type="button" id="navManagerBtn" data-page="manager">⚙ Director | ዳይሬክተር</button>
</nav>
<section id="home" class="panel">
<h2>Guder Bingo | ጉደር ቢንጎ</h2>
<button type="button" id="homeDepositBtn" class="full">Deposit | ገንዘብ አስገባ</button>
</section>
<section id="play" class="panel hidden">
<h2>🎮 LIVE GAME | ቀጥታ ጨዋታ</h2>
<div id="gameStatus" class="status">Connecting…</div>
<div class="row">
<div class="metric">PHASE | ደረጃ<b id="phase">--</b></div>
<div class="metric">TIME | ጊዜ<b id="timeLeft">--</b></div>
<div class="metric">ROOM | ዙር<b id="roomId">--</b></div>
</div>
<h3 class="selection-heading">
ካርቴላ ይምረጡ (1–800) • <span id="selectionClock">--</span> • <span id="selectionBalance">0.00 ETB</span>
</h3>
<div class="small">Gold: available | ወርቃማ፦ ክፍት • Green: yours | አረንጓዴ፦ የእርስዎ • Grey: taken | ግራጫ፦ የተያዘ</div>
<div id="lowBalance" class="status bad hidden">
Insufficient balance. Please deposit at least 10 ETB to select a cartela. | በቂ ሂሳብ የለዎትም። ቢያንስ 10 ብር ያስገቡ።
<button type="button" id="lowBalanceDepositBtn" class="secondary">Deposit | ገንዘብ አስገባ</button>
</div>
<div id="cartelas" class="cartelas"></div>
<div id="selectionMessage" class="status">You can watch without a balance. | ሂሳብ ባይኖርዎትም መመልከት ይችላሉ።</div>
<div class="audio-controls">
<button type="button" id="startPlayButton">▶ Play Game | ጨዋታ ጀምር</button>
<button type="button" id="testSoundButton">🔊 Test Sound | ድምፅ ይሞክሩ</button>
</div>
<div class="audio-hint">Tap screen or Test Sound for Amharic voice | ለአማርኛ ድምፅ ስክሪኑን ይንኩ</div>
<div class="live-layout">
<div>
<h3>NUMBER CALLING BOARD | የቁጥር መጥሪያ ሰሌዳ</h3>
<div class="board-stats-bar" id="boardStatsBar">
<div class="board-stat"><span>Game Id</span><b id="boardGameId">--</b></div>
<div class="board-stat"><span>Derash</span><b id="boardDerash">0</b></div>
<div class="board-stat"><span>Players</span><b id="boardPlayers">0</b></div>
<div class="board-stat"><span>Stake</span><b id="boardStake">10</b></div>
<div class="board-stat"><span>Called</span><b id="boardCalled">0</b></div>
</div>
<div class="current" id="lastCall">Waiting for first number | በመጠበቅ ላይ</div>
<div class="bingo-head"><div>B</div><div>I</div><div>N</div><div>G</div><div>O</div></div>
<div id="calledBoard" class="bingo-board" style="margin-top:5px"></div>
</div>
<div>
<h3>YOUR CARTELA | የእርስዎ ካርቴላ</h3>
<div id="myCard" class="status playing-cartela">No cartela selected yet. | ካርቴላ አልመረጡም።</div>
<button type="button" id="claimButton" class="full" disabled>🏆 BINGO! | ቢንጎ!</button>
<div id="claimHint" class="small">Complete a horizontal, vertical, or diagonal line to activate BINGO. | አግድም፣ አቀባዊ ወይም ሰያፍ መስመር ሲሞላ ቢንጎ ይነቃል።</div>
<h3>RECENT WINNERS | የቅርብ አሸናፊዎች</h3>
<div id="recentWinners" class="status">No winners yet. | አሸናፊ የለም።</div>
</div>
</div>
</section>
<section id="deposit" class="panel hidden">
<h2>💰 Deposit | ገንዘብ ማስገባት</h2>
<div class="status">
<b>TeleBirr | ቴሌብር</b><br>
<span id="telebirrNumber" class="telebirr-number-green" title="Tap to copy | ለመቅዳት ይንኩ">0913706670</span>
<span id="copyFeedback" class="copy-feedback hidden"></span><br>
<button type="button" id="copyTelebirrBtn" class="secondary">Copy number | ቁጥሩን ቅዳ</button>
</div>
<p>1. Transfer using TeleBirr. 2. Copy the complete receipt text. 3. Open the Guder Bingo bot, send /start, choose Deposit and submit the receipt.</p>
<p>1. በቴሌብር ያስተላልፉ። 2. የደረሰኙን ጽሑፍ ይቅዱ። 3. ቦቱን ከፍተው /start ይላኩ፤ Deposit በመጫን ደረሰኙን ያስገቡ።</p>
<button type="button" id="openBotDepositBtn" class="full">Open Telegram Bot | ቴሌግራም ቦትን ክፈት</button>
<div class="small">Receipt submission is recorded for manager verification before wallet credit. | ደረሰኙ ከተላከ በኋላ በአስተዳዳሪ ተረጋግጦ ሂሳብዎ ይጨመራል።</div>
</section>
<section id="wallet" class="panel hidden">
<h2>👛 My Wallet | የእኔ ሂሳብ</h2>
<div id="walletDetails" class="status">Available balance | ያለው ሂሳብ: 0.00 ETB</div>
<button type="button" id="refreshWalletBtn" class="secondary full">Refresh balance | ሂሳቡን አድስ</button>
<button type="button" id="walletDepositBtn" class="full" style="margin-top:8px">Deposit | ገንዘብ አስገባ</button>
<h3>Save your phone number | ስልክ ቁጥርዎን ያስቀምጡ</h3>
<input id="playerPhone" type="tel" placeholder="Your phone number | የስልክ ቁጥርዎ">
<button type="button" id="savePhoneBtn" class="secondary full">Save phone | ቁጥሩን አስቀምጥ</button>
</section>
<section id="history" class="panel hidden">
<h2>🏆 Game History | ጨዋታ ታሪክ</h2>
<div id="historyList" class="status">Loading…</div>
</section>
<section id="manager" class="panel hidden">
<h2>🔐 Manager / Director Panel | የአስተዳዳሪ ፓነል</h2>
<div class="small">Restricted manager access. Enter your private manager PIN. | ለአስተዳዳሪው ብቻ የተፈቀደ ነው። የግል ፒን ያስገቡ።</div>
<div id="managerLogin">
<label for="managerPin">Manager PIN | የአስተዳዳሪ ፒን</label>
<input id="managerPin" type="password" inputmode="numeric" autocomplete="off" placeholder="Enter private PIN">
<button type="button" id="managerLoginBtn" class="full">Unlock Manager Panel | የአስተዳዳሪ ፓነሉን ክፈት</button>
</div>
<div id="managerMessage" class="status hidden"></div>
<div id="managerData" class="hidden">
<h3>System overview | የስርዓቱ አጠቃላይ ሁኔታ</h3>
<div class="row">
<div class="metric">Players | ተጫዋቾች<b id="mPlayers">0</b></div>
<div class="metric">Deposits | ገቢ<b id="mDeposits">0</b></div>
<div class="metric">Winners | አሸናፊዎች<b id="mWinners">0</b></div>
</div>
<div class="row">
<div class="metric">Total deposits | ጠቅላላ ገቢ<b id="mTotalDeposits">0 ETB</b></div>
<div class="metric">Total balance | ጠቅላላ ሂሳብ<b id="mTotalBalance">0 ETB</b></div>
</div>
<div id="mRoom" class="status">Game status | የጨዋታ ሁኔታ</div>
<h3>Live game monitoring | የቀጥታ ጨዋታ ክትትል</h3>
<div id="mLiveGame" class="status">Loading…</div>
<h3>Registered players | የተመዘገቡ ተጫዋቾች</h3>
<div class="table-wrap">
<table>
<thead><tr><th>Telegram ID</th><th>Name</th><th>Phone</th><th>Balance</th></tr></thead>
<tbody id="mPlayersTable"><tr><td colspan="4">Loading players…</td></tr></tbody>
</table>
</div>
<h3>Deposits history | የገቢ ደረሰኞች</h3>
<div id="mDepositList" class="status">No deposits</div>
<h3>Winners register | የአሸናፊዎች መዝገብ</h3>
<div class="table-wrap">
<table>
<thead><tr><th>No.</th><th>Winner</th><th>Phone</th><th>Session</th><th>Cartela</th><th>Prize amount</th><th>Date</th></tr></thead>
<tbody id="mWinnerTable"><tr><td colspan="7">No winners yet</td></tr></tbody>
</table>
</div>
<h3>Game rooms | የጨዋታ ዙሮች</h3>
<div class="table-wrap">
<table>
<thead><tr><th>Room</th><th>Status</th><th>Selections</th><th>Called numbers</th><th>Start time</th></tr></thead>
<tbody id="mRoomsTable"><tr><td colspan="5">Loading rooms…</td></tr></tbody>
</table>
</div>
<h3>Payment / wallet transactions | የክፍያና የሂሳብ እንቅስቃሴ</h3>
<div class="table-wrap">
<table>
<thead><tr><th>Transaction</th><th>Player</th><th>Type</th><th>Amount</th><th>Reference</th><th>Date</th></tr></thead>
<tbody id="mTransactions"><tr><td colspan="6">No transactions</td></tr></tbody>
</table>
</div>
<h3>System configuration and health | የስርዓቱ ውቅርና ጤና</h3>
<div id="mSystem" class="status">Loading system information…</div>
<button type="button" id="managerRefreshBtn" class="secondary full" style="margin-top:12px">Refresh all manager data | ሁሉንም የአስተዳዳሪ መረጃ አድስ</button>
<button type="button" id="managerLogoutBtn" class="danger full" style="margin-top:8px">Lock / Logout | ዝጋ / ውጣ</button>
</div>
</section>
<footer>Guder Bingo | ጉደር ቢንጎ • Play responsibly | በኃላፊነት ይጫወቱ</footer>
</div>
<div id="winnerScreen" class="winner-screen hidden" role="dialog" aria-modal="true">
<div class="winner-box">
<div class="winner-title">🎉 BINGO! 🎉</div>
<div style="font-size:20px;color:var(--gold);font-weight:900">እንኳን ደስ አለዎት!</div>
<div id="winnerName" class="winner-name">Winner</div>
<div id="winnerPrize" class="status">Winner announcement | የአሸናፊ ማስታወቂያ</div>
<div id="winnerCard"></div>
<div id="winnerTimer" class="winner-timer">Next round begins shortly | ቀጣዩ ዙር በቅርቡ ይጀምራል</div>
<button type="button" id="closeWinnerBtn" class="full" style="margin-top:10px">Continue | ቀጥል</button>
</div>
</div>
<script>
(function(){
'use strict';
const tg=window.Telegram&&window.Telegram.WebApp?window.Telegram.WebApp:null;
if(tg){try{tg.ready();}catch(e){}try{tg.expand();}catch(e){}}
const RENDER_API='https://guder-bingo-server.onrender.com';
const hostName=(window.location&&window.location.hostname)||'';
const isSameOrigin=
hostName.indexOf('onrender.com')!==-1||
hostName.indexOf('railway.app')!==-1||
hostName.indexOf('localhost')!==-1||
hostName.indexOf('127.0.0.1')!==-1;
const API=isSameOrigin?'':RENDER_API;
const BOT='https://t.me/guderbingo_bot';
const TELEBIRR_NUMBER='0913706670';
const MIN_STAKE=10;
const DERASH_RATE=0.5;
function $(id){return document.getElementById(id)}
function showBanner(msg,isBad){
const b=$('globalNotice');if(!b)return;
b.textContent=msg;
b.classList.remove('hidden','good','bad');
b.classList.add(isBad?'bad':'good');
}
window.addEventListener('error',function(ev){
showBanner('UI error: '+((ev&&ev.message)||'Script error'),true);
});
window.addEventListener('unhandledrejection',function(ev){
const r=ev&&ev.reason;
showBanner('Request error: '+((r&&(r.message||String(r)))||'Network error'),true);
});
let game={};
let walletBalance=0;
let managerPin='';
let audioUnlocked=false;
let lastAudioRoom=null;
let lastWinnerRoom=null;
let seenCalls=new Set();
let callAudio=Promise.resolve();
let managerRefreshBusy=false;
let cartelaSubmitting=false;
let walletRefreshBusy=false;
let gameRefreshBusy=false;
function headers(extra){
const h=Object.assign({'Content-Type':'application/json'},extra||{});
if(tg&&tg.initData){h['X-Telegram-Init-Data']=tg.initData}
if(managerPin){h['X-Manager-PIN']=managerPin}
return h;
}
async function api(path,opts){
const options=opts||{};
const r=await fetch(API+path,Object.assign({},options,{headers:headers(options.headers||{})}));
const rawText=await r.text();
if(/^\s*</.test(rawText)){throw new Error('Server returned HTML instead of JSON (HTTP '+r.status+')')}
let d={};
try{d=rawText?JSON.parse(rawText):{}}catch(e){throw new Error('Server error (HTTP '+r.status+')')}
if(!r.ok||d.success===false){throw new Error(d.error_am||d.error||d.message||('HTTP '+r.status))}
return d;
}
function money(n){return (Number(n)||0).toFixed(2)}
function compactNum(n){
const v=Number(n);
if(!Number.isFinite(v))return '0';
return Number.isInteger(v)?String(v):v.toFixed(2);
}
function notify(msg){
showBanner(msg,false);
if(tg&&typeof tg.showAlert==='function'){try{tg.showAlert(msg);return}catch(e){}}
}
function safe(v){
return String(v==null?'':v).replace(/[&<>"']/g,function(c){
return {'&':'&','<':'<','>':'>','"':'"',"'":'''}[c];
});
}
function setActiveNavTab(name){
const btns=document.querySelectorAll('.nav button');
for(let i=0;i<btns.length;i++){
const btn=btns[i];
const targetPage=btn.getAttribute('data-page');
btn.classList.toggle('active-tab',Boolean(targetPage&&targetPage===name));
}
}
function showPage(name){
const pages=['home','play','deposit','wallet','history','manager'];
if(pages.indexOf(name)===-1)return;
const welcome=$('welcomePanel');
if(welcome){if(name==='home'){welcome.classList.remove('hidden')}else{welcome.classList.add('hidden')}}
for(let i=0;i<pages.length;i++){
const x=pages[i];const page=$(x);
if(page){page.classList.toggle('hidden',x!==name)}
}
setActiveNavTab(name);
if(name==='play'){unlockAudio();refreshGame().catch(function(){});refreshWallet().catch(function(){})}
else if(name==='wallet'){refreshWallet().catch(function(){})}
else if(name==='history'){refreshHistory().catch(function(){})}
else if(name==='manager'&&managerPin){loadManager().catch(function(){})}
}
function openBotDeposit(){
try{if(tg&&typeof tg.openTelegramLink==='function'){tg.openTelegramLink(BOT);return}}catch(e){}
window.open(BOT,'_blank');
}
function inviteFriends(){
const share='https://t.me/share/url?url='+encodeURIComponent(BOT)+'&text='+encodeURIComponent('Join Guder Bingo | ወደ ጉደር ቢንጎ ይቀላቀሉ');
try{if(tg&&typeof tg.openTelegramLink==='function'){tg.openTelegramLink(share);return}}catch(e){}
if(navigator.clipboard&&navigator.clipboard.writeText){
navigator.clipboard.writeText(BOT).then(function(){notify('Bot link copied | የቦት ሊንክ ተቀድቷል')}).catch(function(){notify('Bot link: '+BOT)});
}else{notify('Bot link: '+BOT)}
}
function showCopyFeedback(msg){
const fb=$('copyFeedback');
if(fb){fb.textContent=msg;fb.classList.remove('hidden')}
}
function fallbackCopy(s){
try{
const ta=document.createElement('textarea');ta.value=s;ta.setAttribute('readonly','');
ta.style.position='fixed';ta.style.left='-9999px';document.body.appendChild(ta);
ta.select();const ok=document.execCommand('copy');document.body.removeChild(ta);return ok;
}catch(e){return false}
}
function copyText(s){
const val=String(s==null?TELEBIRR_NUMBER:s);
if(navigator.clipboard&&navigator.clipboard.writeText){
navigator.clipboard.writeText(val).then(function(){
showCopyFeedback('Copied '+val+' | ተቀድቷል');notify('Copied '+val+' | ተቀድቷል');
}).catch(function(){
if(fallbackCopy(val)){showCopyFeedback('Copied '+val+' | ተቀድቷል');notify('Copied '+val+' | ተቀድቷል')}
else{notify('Number: '+val)}
});
}else if(fallbackCopy(val)){
showCopyFeedback('Copied '+val+' | ተቀድቷል');notify('Copied '+val+' | ተቀድቷል');
}else{notify('Number: '+val)}
}
function unlockAudio(){
if(audioUnlocked)return;
audioUnlocked=true;
try{
const a=new Audio(API+'/bingo_amharic_audio/b1.mp3');a.volume=0;
const p=a.play();
if(p&&p.then){p.then(function(){a.pause();a.currentTime=0}).catch(function(){})}
}catch(e){}
}
function playAudioFile(file){
if(!audioUnlocked)return Promise.resolve();
return new Promise(function(resolve){
try{
const a=new Audio(API+'/bingo_amharic_audio/'+file);a.volume=1;
a.onended=resolve;a.onerror=resolve;
const p=a.play();if(p&&p.catch){p.catch(resolve)}
}catch(e){resolve()}
});
}
function letterForNumber(n){return n<=15?'b':n<=30?'i':n<=45?'n':n<=60?'g':'o'}
function processNewCalls(roomId,numbers){
const list=Array.from(new Set((numbers||[]).map(Number)))
.filter(function(n){return Number.isInteger(n)&&n>=1&&n<=75});
if(String(lastAudioRoom)!==String(roomId)){
lastAudioRoom=roomId;seenCalls=new Set(list);return;
}
const fresh=list.filter(function(n){return !seenCalls.has(n)});
fresh.forEach(function(n){seenCalls.add(n)});
if(fresh.length&&audioUnlocked){
fresh.forEach(function(n){
callAudio=callAudio.then(function(){return playAudioFile(letterForNumber(n)+n+'.mp3')});
});
}
}
async function testAmharicSound(){
unlockAudio();await playAudioFile('b1.mp3');
notify('Sound test completed | የድምፅ ሙከራ ተጠናቋል');
}
async function refreshWallet(){
if(walletRefreshBusy)return;
walletRefreshBusy=true;
try{
const d=await api('/api/wallet');
walletBalance=Number(d.balance!=null?d.balance:0);
if($('balance')){$('balance').textContent=money(walletBalance)+' ETB'}
if($('walletDetails')){$('walletDetails').textContent='Available balance | ያለው ሂሳብ: '+money(walletBalance)+' ETB'}
if($('selectionBalance')){$('selectionBalance').textContent=money(walletBalance)+' ETB'}
updateLowBalanceDisplay();
}catch(e){
if($('walletDetails')){$('walletDetails').textContent='Wallet unavailable | ሂሳቡ አልተገኘም: '+e.message}
}finally{walletRefreshBusy=false}
}
function updateLowBalanceDisplay(){
const hasEnough=walletBalance>=MIN_STAKE;
if($('lowBalance')){
if(!hasEnough&&game.game_status==='OPEN'){$('lowBalance').classList.remove('hidden')}
else{
$('lowBalance').classList.add('hidden');
if(hasEnough&&$('selectionMessage')){
$('selectionMessage').textContent='Select a cartela (1–800) to play. | ለመጫወት ካርቴላ (1–800) ይምረጡ።';
}
}
}
if($('selectionBalance')){$('selectionBalance').textContent=money(walletBalance)+' ETB'}
if($('balance')){$('balance').textContent=money(walletBalance)+' ETB'}
}
function renderBoardStats(d){
const roomIdVal=(d.game_id!=null?d.game_id:(d.room_id!=null?d.room_id:'--'));
const takenCount=Array.isArray(d.taken_cartelas)?d.taken_cartelas.length:0;
const playersVal=Number(d.players_count!=null?d.players_count:(d.players!=null?d.players:takenCount))||0;
const stakeVal=Number(d.stake!=null?d.stake:(d.cartela_stake!=null?d.cartela_stake:MIN_STAKE))||MIN_STAKE;
const derashVal=(d.derash!==undefined&&d.derash!==null)?Number(d.derash):(playersVal*stakeVal*DERASH_RATE);
const calledCount=Array.isArray(d.called_numbers)?d.called_numbers.length:(d.called_count!=null?d.called_count:0);
if($('boardGameId')){$('boardGameId').textContent=String(roomIdVal)}
if($('boardDerash')){$('boardDerash').textContent=compactNum(derashVal)}
if($('boardPlayers')){$('boardPlayers').textContent=compactNum(playersVal)}
if($('boardStake')){$('boardStake').textContent=compactNum(stakeVal)}
if($('boardCalled')){$('boardCalled').textContent=compactNum(calledCount)}
}
function renderCartelas(){
const el=$('cartelas');if(!el)return;el.innerHTML='';
const available=new Set((game.available_cartelas||[]).map(Number));
const taken=new Set((game.taken_cartelas||[]).map(Number));
const own=Number(game.cartela&&game.cartela.cartela_no?game.cartela.cartela_no:0);
const open=!game.game_status||game.game_status==='OPEN'||game.game_status==='WAITING';
for(let i=1;i<=800;i++){
const b=document.createElement('button');b.type='button';b.className='cartela';b.textContent=i;
if(taken.has(i)){b.classList.add('taken')}
if(i===own){b.classList.add('mine')}
const free=available.size?available.has(i):!taken.has(i);
b.disabled=!open||!free||!!own||cartelaSubmitting;
b.setAttribute('data-cartela',String(i));el.appendChild(b);
}
}
function isCellMarked(val,called){
if(String(val).toUpperCase()==='FREE')return true;
const num=Number(val);return Number.isFinite(num)&&called.has(num);
}
function winningLineLabel(matrix,calls){
if(!Array.isArray(matrix)||matrix.length!==5)return '';
if(!matrix.every(function(row){return Array.isArray(row)&&row.length===5}))return '';
const called=new Set((calls||[]).map(Number));
for(let r=0;r<5;r++){
if(matrix[r].every(function(v){return isCellMarked(v,called)}))return 'Horizontal Row '+(r+1);
}
for(let c=0;c<5;c++){
if([0,1,2,3,4].every(function(r){return isCellMarked(matrix[r][c],called)}))return 'Vertical Column '+(c+1);
}
if([0,1,2,3,4].every(function(i){return isCellMarked(matrix[i][i],called)}))return 'Main Diagonal';
if([0,1,2,3,4].every(function(i){return isCellMarked(matrix[i][4-i],called)}))return 'Anti-Diagonal';
return '';
}
function renderCalls(nums){
const el=$('calledBoard');if(!el)return;el.innerHTML='';
const called=new Set((nums||[]).map(Number));
for(let n=1;n<=75;n++){
const c=document.createElement('div');c.className='bingo-cell'+(called.has(n)?' called':'');
c.textContent=n;el.appendChild(c);
}
if($('lastCall')){
if(nums&&nums.length){
const n=Number(nums[nums.length-1]);
$('lastCall').textContent='LAST CALL | የመጨረሻ ጥሪ: '+letterForNumber(n).toUpperCase()+' '+n;
}else{$('lastCall').textContent='Waiting for first number | የመጀመሪያ ቁጥርን በመጠበቅ ላይ'}
}
}
function makeCardElement(numbers,calls){
const wrapper=document.createElement('div');
const headerRow=document.createElement('div');headerRow.className='card-letters';
['B','I','N','G','O'].forEach(function(ch){
const h=document.createElement('div');h.textContent=ch;headerRow.appendChild(h);
});
const grid=document.createElement('div');grid.className='card';
const called=new Set((calls||[]).map(Number));
(Array.isArray(numbers)?numbers:[]).forEach(function(row){
if(!Array.isArray(row))return;
row.forEach(function(v){
const cell=document.createElement('div');cell.textContent=v;
if(String(v).toUpperCase()==='FREE'){cell.classList.add('free')}
else if(called.has(Number(v))){cell.classList.add('hit')}
grid.appendChild(cell);
});
});
wrapper.append(headerRow,grid);return wrapper;
}
function renderMyCard(card,calls){
const el=$('myCard');if(!el)return;el.innerHTML='';
if(!card){
el.textContent='No cartela selected yet. | ካርቴላ አልመረጡም።';
if($('claimButton')){$('claimButton').disabled=true}
return;
}
const cardNo=Number(card.cartela_no);
const title=document.createElement('div');title.className='playing-card-title';
const bingoSpan=document.createElement('span');bingoSpan.className='bingo-red';bingoSpan.textContent='BINGO';
const cardLabel=document.createElement('span');cardLabel.textContent='• Cartela #'+cardNo;
title.append(bingoSpan,cardLabel);
el.append(title,makeCardElement(card.numbers,calls));
const lineName=(game.game_status==='RUNNING'||game.game_status==='PLAYING')?winningLineLabel(card.numbers,calls):'';
const ready=Boolean(lineName);
if($('claimButton')){$('claimButton').disabled=!ready}
if($('claimHint')){
$('claimHint').textContent=ready
?('Winning line ('+lineName+'). Press BINGO now! | አሸናፊ መስመር ('+lineName+') ተገኝቷል። ቢንጎ ይጫኑ!')
:'Complete a horizontal, vertical, or diagonal line to activate BINGO. | አግድም፣ አቀባዊ ወይም ሰያፍ መስመር ሲሞላ ቢንጎ ይነቃል።';
}
}
function renderWinners(list){
const el=$('recentWinners');if(!el)return;el.innerHTML='';
if(!list||!list.length){
el.textContent='No recorded winners yet. | እስካሁን አሸናፊ አልተመዘገበም።';return;
}
list.forEach(function(w){
const d=document.createElement('div');d.className='list-item';
const cNo=(w.cartela_no!=null?w.cartela_no:(w.cartela!=null?w.cartela:'--'));
d.textContent=(w.winner_name||w.winner||'Player')+' • Cartela '+cNo+' • '+(w.date||w.created_at||'');
el.append(d);
});
}
function renderWinnerScreen(d){
const room=d.room||{};
if(d.game_status!=='COMPLETED'){
if($('winnerScreen')){$('winnerScreen').classList.add('hidden')}
return;
}
const winner=(d.winners||[]).find(function(w){return Number(w.room_id)===Number(d.room_id)});
const winnerName=(winner&&(winner.winner_name||winner.winner))||room.winner_name;
if(!winnerName)return;
if($('winnerScreen')){$('winnerScreen').classList.remove('hidden')}
if($('winnerName')){$('winnerName').textContent=winnerName}
const winnerCartela=(winner&&(winner.cartela_no||winner.cartela))||room.winner_cartela||'--';
if($('winnerPrize')){$('winnerPrize').textContent='Winning cartela | የአሸናፊው ካርቴላ: #'+winnerCartela}
if($('winnerCard')){$('winnerCard').innerHTML=''}
const card=(d.selections||[]).find(function(s){return Number(s.cartela_no)===Number(winnerCartela)});
if(card&&$('winnerCard')){
const label=document.createElement('div');
label.textContent='Winning cartela | የአሸናፊው ካርቴላ #'+card.cartela_no;
$('winnerCard').append(label,makeCardElement(card.numbers,d.called_numbers||[]));
}
if($('winnerTimer')){
$('winnerTimer').textContent='Next round begins in '+(d.remaining_seconds!=null?d.remaining_seconds:0)+' seconds | ቀጣዩ ዙር በቅርቡ ይጀምራል';
}
if(lastWinnerRoom!==d.room_id&&audioUnlocked){
lastWinnerRoom=d.room_id;
playAudioFile('bingo.mp3').then(function(){return playAudioFile('classical_victory.mp3')});
}
}
async function refreshGame(){
if(gameRefreshBusy)return;gameRefreshBusy=true;
try{
const d=await api('/api/game/state');game=d;
const status=String(d.game_status||'OPEN').toUpperCase();
document.body.classList.toggle('phase-open',status==='OPEN'||status==='REGISTRATION'||status==='WAITING');
document.body.classList.toggle('phase-running',status==='RUNNING'||status==='PLAYING'||status==='PREPARING');
if($('phase')){$('phase').textContent=status}
if($('roomId')){$('roomId').textContent='#'+(d.room_id||d.game_id||'--')}
if($('timeLeft')){$('timeLeft').textContent=(d.remaining_seconds!=null?d.remaining_seconds:'--')+'s'}
if($('selectionClock')){$('selectionClock').textContent=(d.remaining_seconds!=null?d.remaining_seconds:'--')+'s'}
if($('gameStatus')){$('gameStatus').textContent='Round #'+(d.room_id||'--')+' • '+status}
if(d.balance!=null){
walletBalance=Number(d.balance)||0;
if($('balance')){$('balance').textContent=money(walletBalance)+' ETB'}
if($('selectionBalance')){$('selectionBalance').textContent=money(walletBalance)+' ETB'}
updateLowBalanceDisplay();
}
renderBoardStats(d);
renderCartelas();
const called=d.called_numbers||[];
processNewCalls(d.room_id||d.game_id,called);
renderCalls(called);
renderMyCard(d.cartela,called);
renderWinners(d.winners||[]);
renderWinnerScreen(d);
}catch(e){
if($('gameStatus')){$('gameStatus').textContent='Status error: '+e.message}
}finally{gameRefreshBusy=false}
}
async function selectCartela(num){
if(cartelaSubmitting)return;cartelaSubmitting=true;renderCartelas();
try{
const d=await api('/api/cartela/select',{method:'POST',body:JSON.stringify({cartela_no:num})});
if(d.balance!=null){walletBalance=Number(d.balance)||0}
notify('Cartela #'+num+' selected | ካርቴላ #'+num+' ተመርጧል');
await refreshGame();await refreshWallet();
}catch(e){notify(e.message)}
finally{cartelaSubmitting=false;renderCartelas()}
}
async function claimBingo(){
const cardNo=game.cartela&&game.cartela.cartela_no;
if(!cardNo)return;
if($('claimButton')){$('claimButton').disabled=true}
try{
const d=await api('/api/game/claim',{method:'POST',body:JSON.stringify({cartela_no:cardNo})});
notify('BINGO verified! | ቢንጎ ተረጋግጧል!');
await refreshGame();await refreshWallet();
if(d.balance!=null&&$('balance')){$('balance').textContent=money(d.balance)+' ETB'}
}catch(e){notify(e.message)}
finally{renderMyCard(game.cartela,game.called_numbers||[])}
}
async function savePhone(){
const phone=($('playerPhone')&&$('playerPhone').value||'').trim();
if(!phone){notify('Enter a phone number | የስልክ ቁጥር ያስገቡ');return}
try{
await api('/api/profile/phone',{method:'POST',body:JSON.stringify({phone:phone})});
notify('Phone number saved | ስልክ ቁጥር ተቀምጧል');
}catch(e){notify(e.message)}
}
async function refreshHistory(){
const el=$('historyList');if(!el)return;
try{
const d=await api('/api/history');
const list=d.winners||[];
if(!list.length){el.textContent='No game history yet. | የጨዋታ ታሪክ የለም።';return}
el.innerHTML=list.map(function(w){
return '<div class="list-item">Round #'+safe(w.room_id)+' • <b>'+safe(w.winner_name||'Player')+'</b> • Cartela #'+safe(w.cartela_no)+' • '+money(w.prize_amount)+' ETB • '+safe(w.created_at||'')+'</div>';
}).join('');
}catch(e){el.textContent='History error: '+e.message}
}
async function loadManager(){
if(managerRefreshBusy||!managerPin)return;
managerRefreshBusy=true;
try{
const d=await api('/api/manager/overview');
if($('mPlayers')){$('mPlayers').textContent=String(d.players_count||0)}
if($('mDeposits')){$('mDeposits').textContent=String(d.deposits_count||0)}
if($('mWinners')){$('mWinners').textContent=String(d.winners_count||0)}
if($('mTotalDeposits')){$('mTotalDeposits').textContent=money(d.total_deposits||0)+' ETB'}
if($('mTotalBalance')){$('mTotalBalance').textContent=money(d.total_balance||0)+' ETB'}
const players=d.players||[];
if($('mPlayersTable')){
$('mPlayersTable').innerHTML=players.length?players.map(function(p){
return '<tr><td>'+safe(p.telegram_id)+'</td><td>'+safe(p.first_name||'')+'</td><td>'+safe(p.phone_number||'')+'</td><td>'+money(p.balance)+' ETB</td></tr>';
}).join(''):'<tr><td colspan="4">No players</td></tr>';
}
const deposits=d.deposits||[];
if($('mDepositList')){
$('mDepositList').innerHTML=deposits.length?deposits.map(function(dep){
const id=dep.deposit_id||dep.id;
const pending=dep.status==='PROVISIONAL'||dep.status==='PENDING';
return '<div class="list-item">#'+safe(id)+' • User '+safe(dep.user_id||dep.telegram_id)+' • '+money(dep.amount)+' ETB • <b>'+safe(dep.status)+'</b> '+(pending?'<button type="button" data-approve-deposit="'+safe(id)+'">Approve</button>':'')+'</div>';
}).join(''):'No deposits';
}
const winners=d.winners||[];
if($('mWinnerTable')){
$('mWinnerTable').innerHTML=winners.length?winners.map(function(w,i){
return '<tr><td>'+(i+1)+'</td><td>'+safe(w.winner_name)+'</td><td>'+safe(w.phone_number||'')+'</td><td>#'+safe(w.room_id)+'</td><td>#'+safe(w.cartela_no)+'</td><td>'+money(w.prize_amount)+' ETB</td><td>'+safe(w.created_at||'')+'</td></tr>';
}).join(''):'<tr><td colspan="7">No winners yet</td></tr>';
}
}catch(e){
const msg=$('managerMessage');
if(msg){msg.textContent='Manager error: '+e.message;msg.classList.remove('hidden');msg.classList.add('bad')}
}finally{managerRefreshBusy=false}
}
['navGameBtn','navHistoryBtn','navWalletBtn','navManagerBtn'].forEach(function(id){
const b=$(id);
const page=b&&b.getAttribute('data-page');
if(b&&page){
b.addEventListener('click',function(e){e.preventDefault();e.stopPropagation();unlockAudio();showPage(page);});
}
});
if($('navInviteBtn')){
$('navInviteBtn').addEventListener('click',function(e){e.preventDefault();e.stopPropagation();unlockAudio();inviteFriends();});
}
document.addEventListener('click',function(ev){
unlockAudio();
const target=ev.target.closest('button,[data-cartela],[data-approve-deposit]');
if(!target)return;
const page=target.getAttribute('data-page');
if(page){showPage(page);return}
const action=target.getAttribute('data-action');
if(action==='invite'){inviteFriends();return}
if(target.hasAttribute('data-cartela')){selectCartela(Number(target.getAttribute('data-cartela')));return}
if(target.hasAttribute('data-approve-deposit')){
const id=target.getAttribute('data-approve-deposit');
api('/api/manager/deposits/'+encodeURIComponent(id)+'/approve',{method:'POST',body:'{}'})
.then(function(){notify('Deposit approved');return loadManager()})
.catch(function(e){notify(e.message)});
}
});
if($('welcomeStartBtn')){$('welcomeStartBtn').addEventListener('click',function(){unlockAudio();showPage('play')})}
if($('homeDepositBtn')){$('homeDepositBtn').addEventListener('click',function(){showPage('deposit')})}
if($('lowBalanceDepositBtn')){$('lowBalanceDepositBtn').addEventListener('click',function(){showPage('deposit')})}
if($('walletDepositBtn')){$('walletDepositBtn').addEventListener('click',function(){showPage('deposit')})}
if($('openBotDepositBtn')){$('openBotDepositBtn').addEventListener('click',openBotDeposit)}
if($('copyTelebirrBtn')){$('copyTelebirrBtn').addEventListener('click',function(){copyText(TELEBIRR_NUMBER)})}
if($('telebirrNumber')){$('telebirrNumber').addEventListener('click',function(){copyText(TELEBIRR_NUMBER)})}
if($('startPlayButton')){$('startPlayButton').addEventListener('click',function(){unlockAudio();refreshGame()})}
if($('testSoundButton')){$('testSoundButton').addEventListener('click',testAmharicSound)}
if($('closeWinnerBtn')){$('closeWinnerBtn').addEventListener('click',function(){if($('winnerScreen')){$('winnerScreen').classList.add('hidden')}})}
if($('claimButton')){$('claimButton').addEventListener('click',claimBingo)}
if($('refreshWalletBtn')){$('refreshWalletBtn').addEventListener('click',refreshWallet)}
if($('savePhoneBtn')){$('savePhoneBtn').addEventListener('click',savePhone)}
if($('managerLoginBtn')){$('managerLoginBtn').addEventListener('click',function(){
const pin=($('managerPin')&&$('managerPin').value||'').trim();
if(!pin){notify('Enter manager PIN');return}
managerPin=pin;
if($('managerLogin')){$('managerLogin').classList.add('hidden')}
if($('managerData')){$('managerData').classList.remove('hidden')}
loadManager();
})}
if($('managerLogoutBtn')){$('managerLogoutBtn').addEventListener('click',function(){
managerPin='';
if($('managerPin')){$('managerPin').value=''}
if($('managerData')){$('managerData').classList.add('hidden')}
if($('managerLogin')){$('managerLogin').classList.remove('hidden')}
})}
if($('managerRefreshBtn')){$('managerRefreshBtn').addEventListener('click',loadManager)}
const u=tg&&tg.initDataUnsafe&&tg.initDataUnsafe.user;
if(u&&$('playerName')){$('playerName').textContent='Player: '+(u.first_name||'')+(u.username?' (@'+u.username+')':'')}
setInterval(function(){
refreshGame().catch(function(){});
if(managerPin){loadManager().catch(function(){})}
},3000);
refreshGame().catch(function(){});
refreshWallet().catch(function(){});
})();
</script>
</body>
</html>
