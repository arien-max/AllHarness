/* Harness 中心目录：顶部客户端选择条 + 单客户端详情面板。
   为什么从 grid-3 全铺改掉：客户端超过 9 个后三列卡片被压窄、底部行被视口遮挡、
   操作按钮挤成一团；「选一看一」让选中客户端拿到整宽面板，
   而选择条本身仍能一眼扫完全部客户端的就绪状态。
   选中态存 localStorage：探测/检查更新会触发整树重绘，不能每次跳回第一个。 */

// 统一按 16 × 16 绘制，收敛细节以便在矩阵和执行记录的小徽标里辨认。
// 每组颜色分别用于浅色和深色主题，状态色仍由卡片的状态点表达。
var HARNESS_MARKS = {
  codex: ['#5940bd', '#b9a7ff',
    '<path d="M5.1 12.9a2.9 2.9 0 0 1-2.7-3.8 2.8 2.8 0 0 1 1.7-3.8 3.3 3.3 0 0 1 5.2-2 2.8 2.8 0 0 1 3.5 2.4 2.9 2.9 0 0 1 .7 4.5 2.8 2.8 0 0 1-4 2.7 3 3 0 0 1-4.4 0Z"/><path d="m5.4 6.5 1.8 1.6-1.8 1.6m3.3.2h2.4"/>'],
  devin: ['#08728a', '#67dff3',
    '<path d="m8 1.8 5.4 3.1v6.2L8 14.2l-5.4-3.1V4.9Z"/><path d="M6 5.2h2.1a2.8 2.8 0 0 1 0 5.6H6Z"/>'],
  'claude-code': ['#a3472d', '#ffa781',
    '<path d="m8 1.5.5 4.6 2.8-3.7-1.4 4.4 4.4-1.7-3.6 3 4.4.4-4.6 1.1 3.2 3.3-4.1-2.1.9 4.3-2.4-3.9-1.7 3.9.2-4.6-4 2.3L5.8 9 .9 8.5l4.7-1.1L2 4.5l4.4 1.7-1.1-4.4L7.4 6Z" fill="currentColor" stroke="none"/>'],
  opencode: ['#5b5149', '#eadecf',
    '<path d="M3 2.5h10v11H3Zm2.6 2.6v5.8h4.8V5.1Z" fill="currentColor" fill-rule="evenodd" stroke="none"/><path d="M5.6 8.9h4.8v2H5.6z" fill="currentColor" stroke="none" opacity=".4"/>'],
  'gemini-cli': ['#2858b7', '#8fc1ff',
    '<path d="M8 1a8.2 8.2 0 0 0 7 7 8.2 8.2 0 0 0-7 7 8.2 8.2 0 0 0-7-7 8.2 8.2 0 0 0 7-7Z" fill="currentColor" stroke="none"/>'],
  agy: ['#335cbd', '#98b3ff',
    '<path d="M2.5 9.7 6.1 3.9c.9-1.5 2.9-1.5 3.8 0l3.6 5.8M5.2 9.7l1.7 1.5-1.7 1.5m3.7 0h2.2"/>'],
  aider: ['#855022', '#efb36f',
    '<path d="M3.7 4.8v6.4m1.6-8c3.1 0 3.5 4.8 5.5 4.8"/><circle cx="3.7" cy="3.2" r="1.6"/><circle cx="3.7" cy="12.8" r="1.6"/><circle cx="12.4" cy="8" r="1.6"/>'],
  antigravity: ['#335cbd', '#98b3ff',
    '<path d="M2.1 11.8 6.3 4.3a2 2 0 0 1 3.4 0l4.2 7.5a1 1 0 0 1-1.6 1.2L9 9.7a1.4 1.4 0 0 0-2 0L3.7 13a1 1 0 0 1-1.6-1.2Z" fill="currentColor" stroke="none"/>'],
  cursor: ['#334155', '#e6edf7',
    '<path d="m8 1.6 5.7 3.2L8 8.1 2.3 4.8Z" fill="currentColor" stroke="none"/><path d="m2.3 5.4 5.3 3.1v6L2.3 11Z" fill="currentColor" stroke="none" opacity=".58"/><path d="m8.4 8.5 5.3-3.1V11l-5.3 3.5Z" fill="currentColor" stroke="none" opacity=".88"/>'],
  windsurf: ['#253c38', '#dcf4ed',
    '<path d="M1.8 9.5c1.1 1.7 2.3 2.5 3.4 2.1 1.7-.5 1.5-4.7 3.2-5.2 1.6-.5 2.5 3.7 4.2 3.1.8-.3 1.3-1 1.6-2.3M5.1 8.5c.6-1.3.9-3.7 2.6-4.3 1.4-.5 2.6.3 3.4 1.7"/>'],
  trae: ['#087055', '#76e9bf',
    '<path d="M2 3h12v3.1H9.7V13H6.3V6.1H2Z" fill="currentColor" stroke="none"/><path d="M2 9.5h2.5V13H2zm9.5 0H14V13h-2.5z" fill="currentColor" stroke="none" opacity=".45"/>'],
  workbuddy: ['#08735d', '#79ebc3',
    '<circle cx="8" cy="8" r="6.5" fill="currentColor" stroke="none"/>' +
    '<path d="M2.1 9.5c2 .6 3.3.2 4.8-.9 1.7-1.4 3.8-2.7 6.3-3.7M7.9 11.1l.7 1.2m2.8-3.1.7 1.2" stroke="var(--harness-mark-cutout)" stroke-width="1.65"/>'],
  codebuddy: ['#9c3d59', '#ffa2bb',
    '<path d="m5.1 4.2-3 3.8 3 3.8m5.8-7.6 3 3.8-3 3.8m-3.8-1.3 1.8-5"/><circle cx="12.7" cy="2.3" r=".9" fill="currentColor" stroke="none"/>'],
  idea: ['#97335a', '#ff9cbe',
    '<path d="M2.3 2.3h11.4v11.4H2.3z" fill="currentColor" stroke="none"/><path d="M5.1 5.2v3.1m4.9-3.1v2.3c0 1.1-1.1 1.4-1.7.7m-3.2 3.3h3.2" stroke="var(--harness-mark-cutout)"/>'],
  // DeepSeek Harness 官方 favicon 的轮廓，按徽标画布缩放并使用明暗主题单色。
  'deepseek-harness': ['#222632', '#f1f4fa',
    '<path transform="translate(.5 .5) scale(.3)" fill="currentColor" stroke="none" fill-rule="nonzero" d="' +
    'M48.8354 10.0479C48.3232 9.79199 48.1025 10.2798 47.8032 10.5278C47.7007 10.6079 47.6143 10.7119 47.5273 ' +
    '10.8076C46.7793 11.624 45.9048 12.1597 44.7622 12.0957C43.0923 12 41.666 12.5356 40.4058 13.8398C40.1377 ' +
    '12.2319 39.2476 11.272 37.8926 10.6558C37.1836 10.3359 36.4668 10.0156 35.9702 9.31982C35.6235 8.82373 ' +
    '35.5293 8.27197 35.356 7.72754C35.2456 7.3999 35.1353 7.06396 34.7651 7.00781C34.3633 6.94385 34.2056 ' +
    '7.2876 34.0479 7.57568C33.418 8.75195 33.1733 10.0479 33.1973 11.3599C33.2524 14.312 34.4736 16.6641 ' +
    '36.8999 18.3359C37.1758 18.5278 37.2466 18.7197 37.1597 19C36.9946 19.5757 36.7974 20.1357 36.624 ' +
    '20.7119C36.5137 21.0801 36.3486 21.1597 35.9624 21C34.6309 20.4321 33.481 19.5918 32.4644 18.5757C30.7393 ' +
    '16.8721 29.1792 14.9917 27.2334 13.52C26.7764 13.1758 26.3193 12.856 25.8467 12.5518C23.8618 10.584 ' +
    '26.1069 8.96777 26.627 8.77588C27.1704 8.57568 26.8159 7.8877 25.0591 7.896C23.3022 7.90381 21.6953 ' +
    '8.50391 19.647 9.30371C19.3477 9.42383 19.0322 9.51172 18.7095 9.58398C16.8501 9.22363 14.9199 9.14355 ' +
    '12.9033 9.37598C9.10596 9.80762 6.07275 11.6396 3.84326 14.7681C1.16455 18.5278 0.53418 22.7998 1.30664 ' +
    '27.2559C2.11768 31.9521 4.46582 35.8398 8.07373 38.8799C11.8159 42.0322 16.1255 43.5762 21.041 ' +
    '43.2803C24.0269 43.104 27.3516 42.6963 31.1016 39.4561C32.0469 39.936 33.0396 40.1279 34.686 ' +
    '40.272C35.9546 40.3921 37.1758 40.208 38.1211 40.0078C39.6021 39.688 39.4995 38.2881 38.9639 ' +
    '38.0322C34.623 35.9678 35.5762 36.8081 34.71 36.1279C36.9155 33.4639 40.2402 30.6958 41.54 21.728C41.6426 ' +
    '21.0161 41.5557 20.5679 41.54 19.9917C41.5322 19.6396 41.6108 19.5039 42.0049 19.4639C43.0923 19.3359 ' +
    '44.1479 19.0317 45.1167 18.4878C47.9292 16.9199 49.064 14.3438 49.3315 11.2559C49.3711 10.7837 49.3237 ' +
    '10.2959 48.8354 10.0479Z' +
    'M24.3262 37.8398C20.1196 34.4639 18.0791 33.3521 17.2358 33.3999C16.4482 33.4482 16.5898 34.3682 16.7632 ' +
    '34.9678C16.9443 35.5601 17.1812 35.9683 17.5117 36.4878C17.7402 36.832 17.8979 37.3442 17.2832 ' +
    '37.728C15.9282 38.584 13.5728 37.4399 13.4624 37.3838C10.7207 35.7358 8.42822 33.5601 6.81348 ' +
    '30.584C5.25342 27.7197 4.34766 24.6479 4.19775 21.3677C4.1582 20.5757 4.38672 20.2959 5.15869 ' +
    '20.1519C6.17529 19.96 7.22314 19.9199 8.23926 20.0718C12.5327 20.7119 16.1885 22.6719 19.2529 ' +
    '25.7759C21.002 27.5439 22.3252 29.6558 23.6885 31.7202C25.1377 33.9121 26.6978 36 28.6831 37.7119C29.3843 ' +
    '38.312 29.9434 38.7681 30.479 39.104C28.8643 39.2881 26.1699 39.3281 24.3262 37.8398Z' +
    'M26.3433 24.6001C26.3433 24.248 26.6191 23.9678 26.9658 23.9678C27.0444 23.9678 27.1152 23.9839 27.1782 ' +
    '24.0078C27.2651 24.04 27.3438 24.0879 27.4067 24.1602C27.5171 24.272 27.5801 24.4321 27.5801 ' +
    '24.6001C27.5801 24.9521 27.3042 25.2319 26.9575 25.2319C26.6108 25.2319 26.3433 24.9521 26.3433 24.6001Z' +
    'M32.6064 27.8799C32.2046 28.0479 31.8027 28.1919 31.4165 28.208C30.8179 28.2397 30.1641 27.9922 29.8096 ' +
    '27.688C29.2583 27.2158 28.8643 26.9521 28.6987 26.1279C28.6279 25.7759 28.6675 25.2319 28.7305 ' +
    '24.9199C28.8721 24.248 28.7144 23.8159 28.2495 23.4238C27.8716 23.104 27.3911 23.0161 26.8633 ' +
    '23.0161C26.666 23.0161 26.4849 22.9277 26.3511 22.856C26.1304 22.7441 25.9492 22.4639 26.1226 ' +
    '22.1201C26.1777 22.0078 26.4458 21.7358 26.5088 21.688C27.2256 21.272 28.0527 21.4077 28.8169 ' +
    '21.7197C29.5259 22.0161 30.0615 22.5601 30.834 23.3281C31.6216 24.2559 31.7632 24.5117 32.2124 ' +
    '25.208C32.5669 25.752 32.8901 26.312 33.1104 26.9521C33.2446 27.3521 33.0713 27.6802 32.6064 27.8799Z' +
    '"/>'],
  'mimo-harness': ['#a55118', '#ffb278',
    '<path d="M3 6.7V3.3l3 2a7.5 7.5 0 0 1 4 0l3-2v3.4c1 .8 1.4 1.7 1.4 2.9 0 2.1-1.7 3.3-4 3.3H5.6c-2.3 0-4-1.2-4-3.3C1.6 8.4 2 7.5 3 6.7Z"/><path d="M5.3 9.3h.2m5 0h.2M7 10.7l1 .7 1-.7"/>'],
  'openai-api': ['#3b5250', '#bbdfd5',
    '<path d="M8 2.2a2.2 2.2 0 0 1 3.5 1.5 2.2 2.2 0 0 1 2.3 3.2 2.2 2.2 0 0 1-.9 3.8 2.2 2.2 0 0 1-3.4 2.4 2.2 2.2 0 0 1-4-1.2 2.2 2.2 0 0 1-3.2-2.6 2.2 2.2 0 0 1 .6-3.9 2.2 2.2 0 0 1 3.3-2.1A2.2 2.2 0 0 1 8 2.2Z"/><path d="m8 5 2.5 1.5v3L8 11l-2.5-1.5v-3Z"/>'],
  'copilot-cli': ['#6442a9', '#c9acff',
    '<path d="M3.8 5.8V4.5A2 2 0 0 1 5.8 2.5h4.4a2 2 0 0 1 2 2v1.3m-9 3.3-1.5 1.1v1.5L4 13h8l2.3-1.3v-1.5l-1.5-1.1M6.7 9.2h2.6"/><rect x="2.6" y="5.5" width="4.6" height="3.8" rx="1.3"/><rect x="8.8" y="5.5" width="4.6" height="3.8" rx="1.3"/>'],
  kilocode: ['#5b7750', '#c3f69b',
    '<path d="M3 2.4h2.6v4.8l4.5-4.8h3.2L8.1 8l5.2 5.6h-3.2L5.6 8.8v4.8H3Z" fill="currentColor" stroke="none"/>'],
  cline: ['#265f91', '#90c8ff',
    '<rect x="2.5" y="5.4" width="11" height="7.3" rx="2.4"/><path d="M8 3v2.4M1.2 8.4v1.7m13.6-1.7v1.7m-9-1.1h.2m3.9 0h.2"/>'],
  'roo-code': ['#9b3d2d', '#ffac91',
    '<path d="M4 11c1.3-2.2 3.2-3 5-3.6l1.1-3.1.7 1.4 1.5-2-.1 2.8 1.9.9-1 1.1-2.5-.2-1.6 2.1 2.2 2.7H8.6L7 11.6c-.8 1.3-2.7 1.6-4.7 1.3l-1-1.1Z" fill="currentColor" stroke="none"/>'],
  goose: ['#7a5823', '#edc97a',
    '<path d="M1.6 9.7c2.2 0 3.7 1 5.1 1 1.1 0 1.7-.7 1.7-1.8V6.3a2.8 2.8 0 0 1 5.5-.5l1 .9-2 .9v1.9c0 2.5-1.5 3.7-4.2 3.7H5.2c-1.5 0-2.8-1.2-3.6-3.5Z"/><path d="M11.4 5.7h.1"/>'],
  'qwen-code': ['#6740b7', '#bda4ff',
    '<path d="m8 1.8 2.1 2.7 3.4.2-.3 3.3 1.3 2.9-3.1 1.3L8 14.2l-2.5-2.1-3.1-1.2L3.7 8l-.3-3.3 3.4-.2Z"/><path d="M5.8 9.5 8 5.4l2.2 4.1Zm2.2-1.4 1.6 2.2"/>'],
  amp: ['#aa2d40', '#ff9aad',
    '<path d="M9.2 1.5 2.6 9h4.6L6.4 14.5 13.4 7H8.8Z" fill="currentColor" stroke="none"/>'],
  droid: ['#46516b', '#cad4ef',
    '<path d="M3 7.4a5 5 0 0 1 10 0v4.5l-2.3 1.3H5.3L3 11.9Z"/><path d="M3.3 8h9.4m-7.3 2.2h5.2M8 2.4v-1"/>'],
  kiro: ['#6f3cae', '#d0a6ff',
    '<path d="M2.7 8.4a5.3 5.3 0 0 1 10.6 0v4.3l-2.6-1.5-2.7 1.5-2.7-1.5-2.6 1.5Z" fill="currentColor" stroke="none"/><path d="M6.2 7.6v1.1m3.6-1.1v1.1" stroke="var(--harness-mark-cutout)"/>'],
  'amazon-q': ['#713ba6', '#d6abff',
    '<path d="M8 2.1a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 2.4-.5l2.8 1.1-.9-2.7A5.5 5.5 0 0 0 8 2.1Z"/><path d="m8 8.8 2.4 2"/>'],
  'continue-cli': ['#345c65', '#a3dce3',
    '<path d="M12.6 4.5A5.8 5.8 0 1 0 13 11M5.8 6.2 7.9 8l-2.1 1.8m3.6.1h2.1"/>'],
  auggie: ['#065f92', '#81d0ff',
    '<path d="m2.1 11.8 5.2-8.4a.8.8 0 0 1 1.4 0l5.2 8.4h-3.2L8 7.2l-2.7 4.6Z" fill="currentColor" stroke="none"/><circle cx="8" cy="12.1" r="1.1" fill="currentColor" stroke="none"/>'],
  openhands: ['#8a4e15', '#ffc079',
    '<path d="M7.5 12.1H5.2l-2.4-3 1.1-.8 1.4 1.2V5.2c0-.8 1.2-.8 1.2 0v2.4m2 4.5h2.3l2.4-3-1.1-.8-1.4 1.2V5.2c0-.8-1.2-.8-1.2 0v2.4M8 2.5v1.2"/>'],
  vscode: ['#1366a0', '#77caff',
    '<path d="m11.4 1.5-5.8 5-2.8-2.1L1.5 5.7 4 8l-2.5 2.3 1.3 1.3 2.8-2.1 5.8 5 3.1-1.4V2.9Zm0 4v5L8 8Z" fill="currentColor" fill-rule="evenodd" stroke="none"/>'],
  zed: ['#344b69', '#c3dafa',
    '<path d="M3 2.6h10v2.1L6.3 11h6.6v2.4H3v-2.1L9.6 5H3Z" fill="currentColor" stroke="none"/><path d="M11.8 7.8h2.5" opacity=".65"/>'],
  minimax: ['#252735', '#f2f1fc',
    '<path d="M3.8 4.3c-1.1-.8-2.1.3-1.6 1 .2.3.6.3 1 .2a5.3 5.3 0 0 0 .1 6c-.7.9-.3 2 .7 2.2.7.2 1.3-.2 1.7-.8.2 1 .6 1.5 1.4 1.5s1.2-.5 1.5-1.2c.7.7 1.4 1 2.2.5.7-.4.9-1.4.3-2a5.3 5.3 0 0 0 .8-6.1c.5.2.8.1 1-.2.5-.7-.5-1.7-1.5-1-1.9-2.9-5.5-2.9-7.6-.1Z" transform="translate(.5 -.35)" fill="currentColor" stroke="none"/>'],
  zcode: ['#21242b', '#eff2f7',
    '<path d="M2.5 3.2h5.1L6.3 4.7H2.5zm6 0h5L7 12.8H2.1zm1.2 8.1h3.8v1.5H8.4z" fill="currentColor" stroke="none"/>'],
  grok: ['#24262c', '#f4f5fb',
    '<g transform="translate(.7 .7) scale(.01425)" fill="currentColor" stroke="none">' +
    '<path d="M395.479 633.828L735.91 381.105C752.599 368.715 776.454 373.548 784.406 392.792' +
    'C826.26 494.285 807.561 616.253 724.288 699.996C641.016 783.739 525.151 802.104 419.247 760.277' +
    'L303.556 814.143C469.49 928.202 670.987 899.995 796.901 773.282C896.776 672.843 927.708 535.937 898.785 412.476' +
    'L899.047 412.739C857.105 231.37 909.358 158.874 1016.4 10.6326C1018.93 7.11771 1021.47 3.60279 1024 0' +
    'L883.144 141.651V141.212L395.392 633.916"/>' +
    '<path d="M325.226 695.251C206.128 580.84 226.662 403.776 328.285 301.668C403.431 226.097 526.549 195.254 634.026 240.596' +
    'L749.454 186.994C728.657 171.88 702.007 155.623 671.424 144.2C533.19 86.9942 367.693 115.465 255.323 228.382' +
    'C147.234 337.081 113.244 504.215 171.613 646.833C215.216 753.423 143.739 828.818 71.7385 904.916' +
    'C46.2237 931.893 20.6216 958.87 0 987.429L325.139 695.339"/></g>'],
  kimi: ['#3745b4', '#a9b7ff',
    '<path d="M3 2.3h2.6v5L10 2.3h3.5L8.3 8l5.2 5.7H10L5.6 8.8v4.9H3z" fill="currentColor" stroke="none"/><circle cx="12.1" cy="8" r="1.15" fill="currentColor" stroke="none"/>'],
  mistral: ['#a34a0b', '#ffb26d',
    '<path d="M1.5 3h3.25v2.75h1.6V8h3.3V5.75h1.6V3h3.25v10h-3.25V9.4H9.65v2.3h-3.3V9.4h-1.6V13H1.5Z" fill="currentColor" stroke="none"/>'],
  perplexity: ['#18646f', '#83e0dd',
    '<path d="M8 2v12M2.5 7.1H13.5v4.7L8 7.1l-5.5 4.7Zm1.6 0V2.4L8 6l3.9-3.6v4.7"/>'],
  'meta-ai': ['#1c59b8', '#84c3ff',
    '<path d="M2 10.3c0-3.2 1.6-5.9 3.5-5.9 2.7 0 4.3 7.1 6.9 7.1 1 0 1.6-.8 1.6-2.1 0-2.6-1.5-5-3.3-5-2.6 0-4.3 7.1-6.9 7.1-1 0-1.8-.6-1.8-1.2Z" stroke-width="1.65"/>'],
  cohere: ['#3e6458', '#9ce3c3',
    '<path d="M5.2 2h5.1a2.8 2.8 0 0 1 0 5.6H5.2a2.8 2.8 0 0 1 0-5.6Zm2.2 6.4h2.1a2.7 2.7 0 0 1 0 5.4H7.4a2.7 2.7 0 0 1 0-5.4Z" fill="currentColor" stroke="none"/><circle cx="3" cy="11.1" r="1.6" fill="currentColor" stroke="none" opacity=".58"/>'],
  openrouter: ['#344257', '#ccdaef',
    '<path d="M1.6 8h3c3.3 0 3.6-4.1 6.5-4.1h2.7M11.7 1.9l2.5 2-2.5 2M4.6 8c3.3 0 3.6 4.1 6.5 4.1h2.7m-2.1-2 2.5 2-2.5 2"/>'],
  huggingface: ['#815515', '#ffd77c',
    '<circle cx="8" cy="7.3" r="5.2"/><path d="M5.8 6.4h.1m4.2 0h.1M6.3 8.6a2.1 2.1 0 0 0 3.4 0M2 11.3l1.6 2.2 2.1-.5m8.3-1.7-1.6 2.2-2.1-.5"/>'],
  ollama: ['#364151', '#d3dff0',
    '<path d="M4.1 6.9C2.5 5.8 2.8 2 4 2.2c.8.1 1.7 1.7 2.1 3.1a5.1 5.1 0 0 1 3.8 0c.4-1.4 1.3-3 2.1-3.1 1.2-.2 1.5 3.6-.1 4.7v3.4c0 2.3-1.5 3.5-3.9 3.5s-3.9-1.2-3.9-3.5Zm2.1 1.2h.1m3.4 0h.1M7 10.4l1 .75 1-.75"/>'],
  'lm-studio': ['#5b3da5', '#c5b3ff',
    '<path d="M2.9 2.9h3.8v7.2h6.4v3H2.9Z" fill="currentColor" stroke="none"/><path d="M10 3v4m-2-2h4"/>'],
  'nvidia-nim': ['#4d6f15', '#c4ec79',
    '<path d="M2 8c2.4-3.5 6.8-4.9 10.3-2.3 1.2.9 1.6 1.9 1.6 2.8-2 2.9-5.8 3.6-8.3 1.5-1.8-1.6-.2-3.8 1.9-3.8s2.9 1.1 3 2.3M6.6 3.3a7.5 7.5 0 0 1 7.7 2"/>'],
  replit: ['#a54613', '#ffb27d',
    '<rect x="2.3" y="2.1" width="6.5" height="3.8" rx=".8" fill="currentColor" stroke="none"/><rect x="7.2" y="6.1" width="6.5" height="3.8" rx=".8" fill="currentColor" stroke="none"/><rect x="2.3" y="10.1" width="6.5" height="3.8" rx=".8" fill="currentColor" stroke="none"/>'],
  warp: ['#4e46a4', '#b9b6ff',
    '<path d="M1.7 4.1h2.7l2.1 5.8 1.6-3.7h2.2l.9 3.7 2.5-5.8h1.9l-3.4 8.6H9.9l-1-3.5-1.5 3.5H5z" fill="currentColor" stroke="none"/>'],
  tabnine: ['#6341a1', '#d4b9ff',
    '<path d="M2 3h12v3H9.5v7H6.5V6H2z" fill="currentColor" stroke="none"/><path d="M3.5 9v3m-1.5-1.5h3"/>'],
  'gitlab-duo': ['#a63d1e', '#ffaf89',
    '<path d="m2.2 8.5 2.1-6 2 4.2h3.4l2-4.2 2.1 6L8 13.6z" fill="currentColor" stroke="none"/><path d="m2.3 8.6 4-1.9 1.7 6.8 1.7-6.8 4 1.9" stroke="var(--harness-mark-cutout)" stroke-width=".8"/>'],
  junie: ['#486821', '#d0ec93',
    '<rect x="2.6" y="2.6" width="10.8" height="10.8" rx="3"/><path d="M9.7 5.3v4.1a1.5 1.5 0 0 1-3 0M11.5 3.8v2.6m-1.3-1.3h2.6"/>'],
  blackbox: ['#334050', '#cdd8ef',
    '<path d="m8 1.7 5.6 3.2v6.3L8 14.3l-5.6-3.1V4.9Z" fill="currentColor" stroke="none"/><path d="m4.1 5.8 3.9 2.3 3.9-2.3M8 8.1v4.3" stroke="var(--harness-mark-cutout)" stroke-width="1.15"/>'],
  lingma: ['#1857ab', '#8cc0ff',
    '<path d="m2.3 5.8 3.2-2.2v5.2l3 1.7-3.2 2.1-3-1.7Zm11.4 4.4-3.2 2.2V7.2l-3-1.7 3.2-2.1 3 1.7Z" fill="currentColor" stroke="none"/>'],
  wenxin: ['#344fb0', '#a9beff',
    '<path d="M8 2.3c3.2 0 5.8 2.1 5.8 4.8 0 1.9-1.3 3.4-3.2 4.3l-1.2 2.3-1.3-1.8c-3.6.1-6-2-6-4.8S4.7 2.3 8 2.3Z"/><path d="M5.1 6.8h5.8M6.6 8.9h2.8"/>'],
  comate: ['#26579d', '#90baff',
    '<path d="M11.7 4.2a5 5 0 1 0 0 7.6M5.8 7l-1 1 1 1m3.4-2 1 1-1 1"/>'],
  doubao: ['#265cb4', '#a3c4ff',
    '<path d="M3.7 5.7c0-2.1 1.8-3.5 4.3-3.5s4.3 1.4 4.3 3.5c1.1.7 1.6 1.8 1.6 3 0 2.8-2.4 5.1-5.9 5.1s-5.9-2.3-5.9-5.1c0-1.2.5-2.3 1.6-3Z"/><path d="M5.5 8.2h.1m4.8 0h.1M7 10.4c.7.6 1.3.6 2 0"/>'],
  coze: ['#4b48b4', '#aaa6ff',
    '<path d="M3.2 7.1a4.8 4.8 0 0 1 9.6 0v5.6l-2.4-1.4L8 12.7l-2.4-1.4-2.4 1.4Z" fill="currentColor" stroke="none"/><path d="M6.2 7.3v.8m3.6-.8v.8" stroke="var(--harness-mark-cutout)"/>'],
  yuanbao: ['#087058', '#82ebc2',
    '<path d="M2 7.2C2.4 10.9 4.6 13 8 13c3.3 0 5.6-2.1 6-5.8l-2.7.3A3.4 3.4 0 0 0 8 4.4a3.4 3.4 0 0 0-3.3 3.1Z" fill="currentColor" stroke="none"/><path d="M5.8 9.2h4.4" stroke="var(--harness-mark-cutout)"/>'],
  stepfun: ['#3452a6', '#9ab4ff',
    '<path d="M2.2 9.5h3.4V6.4h3.3V3.3h4.9v3h-2.1v3.1H8.4v3.2H2.2Z" fill="currentColor" stroke="none"/>'],
  spark: ['#7d40a0', '#e0aeff',
    '<path d="m8 1.8 1.3 4.9 4.9 1.3-4.9 1.3L8 14.2l-1.3-4.9L1.8 8l4.9-1.3z"/><path d="M12.1 2v3m-1.5-1.5h3"/>'],
  '01ai': ['#385761', '#a9d5e3',
    '<ellipse cx="5" cy="8" rx="2.4" ry="4.2"/><path d="m9.6 5.6 2.4-1.8v8.4m-2 0h4"/>'],
  'azure-ai': ['#15659f', '#79c7ff',
    '<path d="M6.1 2h3.2L5.6 12.8H1.9zm4.1 1.9 4 8.9H7.1L6 11.3h4.1l-1.5-3.6Z" fill="currentColor" stroke="none"/>'],
  bedrock: ['#955116', '#ffbb82',
    '<path d="m8 2 5.8 3-5.8 3-5.8-3Zm-5.8 6L8 11l5.8-3m-11.6 3L8 14l5.8-3"/>'],
  watsonx: ['#2457b0', '#9ec1ff',
    '<path d="m2.2 4.3 2 7.2 2.2-4 2.2 4 2-7.2M10 6l3.8 5m.1-5-3.8 5"/>'],
  groq: ['#a33a23', '#ffa891',
    '<path d="M11.4 4.1A5.3 5.3 0 1 0 13 8.4H8.1m4.9 0v3.2l-2 2"/>'],
  manus: ['#334151', '#d4e0ef',
    '<path d="M6.4 8.2V3.8a1 1 0 0 1 2 0v3.1l2.4.8a2.3 2.3 0 0 1 1.6 2.6l-.4 2.6H6.1l-3-3.4a1 1 0 0 1 1.5-1.3l1.8 1.4M10.6 3.6l1-1.1m.5 3.2 1.6-.1"/>'],
  poe: ['#573caa', '#c1aaff',
    '<path d="M4.4 3h7.2A2.4 2.4 0 0 1 14 5.4v4.1a2.4 2.4 0 0 1-2.4 2.4H7l-3 1.8v-1.9a2.4 2.4 0 0 1-2-2.3V5.4A2.4 2.4 0 0 1 4.4 3Z"/><path d="M5.5 6.1h.1m4.8 0h.1M6.2 8.6c1.3 1 2.3 1 3.6 0"/>'],
  cherry: ['#ac3457', '#ff9ab7',
    '<path d="M4.2 9.4C6 5.3 8.4 6 9.2 2.2m2.3 7C11.5 6 10.5 3.8 9.2 2.2"/><circle cx="4.1" cy="11.1" r="2.2" fill="currentColor" stroke="none"/><circle cx="11.5" cy="11.1" r="2.2" fill="currentColor" stroke="none"/>'],
  lobehub: ['#3454b6', '#a4bbff',
    '<path d="M3 3.1h3.1v6.5h6.8v3.3H3z" fill="currentColor" stroke="none"/><path d="m9.8 2.7 3.2 3.2-3.2 3.2z" fill="currentColor" stroke="none" opacity=".68"/>'],
  chatbox: ['#245dae', '#9bc5ff',
    '<path d="M4.5 3h7a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H7L4.5 14v-2a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z"/><path d="M5.6 6.5h4.8M5.6 9h3"/>'],
  together: ['#4d459f', '#bcb5ff',
    '<path d="M2.5 6.3V3.6h11v2.7m-8 0v6.2m5-6.2v6.2m-6.8 0h8.6"/>'],
  fireworks: ['#a14720', '#ffb691',
    '<path d="M8 1.6v4.2M8 10.2v4.2M1.6 8h4.2m4.4 0h4.2m-10.9-4.5 3 3m3 3 3 3m0-9-3 3m-3 3-3 3"/>'],
  siliconflow: ['#126b65', '#86e4d8',
    '<path d="M3.1 5.4C4.5 2.6 8.2 3 9.4 5.7s3.5 3 4.5.8M2.1 9.5c1-2.2 3.3-2 4.5.8s4.9 3.1 6.3.3"/>'],
  console: ['#475569', '#b5c3d9',
    '<rect x="2.2" y="3" width="11.6" height="10" rx="2"/><path d="m4.8 6 2 2-2 2m4.1 0h2.4"/>'],
  board: ['#475569', '#b5c3d9',
    '<rect x="2.7" y="2.7" width="10.6" height="10.6" rx="2"/><path d="M6 5.3h4M6 8h4m-4 2.7h2.3"/>']
};

// 展示名称和明确别名只用于选图，不改 Harness 的执行 ID 或连接方式。
var HARNESS_MARK_NAMES = {
  minimax: ['MiniMax', 'MiniMax Code', 'MiniMax Code CLI', 'MiniMax Agent', 'MiniMax MMX', 'MiniMax MMX CLI', 'MiniMax CLI', 'MiniMax Platform CLI', 'MiniMax API', 'MiniMax MCode', 'MCode', 'MMX', 'MMX CLI', '稀宇科技'],
  zcode: ['GLM ZCode', 'Z.ai', 'ZCode CLI', 'GLM', 'GLM CLI', 'GLM ZCode CLI', 'GLM Code', 'Zhipu', 'Zhipu AI', 'Zhipu ZCode', 'Zhipu API', 'Z.ai API', 'Z.ai Coding Plan', 'CodeGeeX', '智谱', '智谱清言'],
  workbuddy: ['WorkBuddy', 'Tencent WorkBuddy', 'Tencent Cloud WorkBuddy', 'WorkBuddy Enterprise', 'WorkBuddy CLI', 'WorkBuddy API', 'WorkBuddy IDE', '腾讯 WorkBuddy', '腾讯云 WorkBuddy'],
  grok: ['Grok', 'Grok Build', 'Grok Build CLI', 'Grok CLI', 'Grok Code', 'Grok API', 'xAI', 'xAI API', 'xAI Grok', 'xAI Grok CLI', 'xAI Grok Build'],
  kimi: ['Kimi', 'Kimi Code', 'Kimi CLI', 'Kimi Code CLI', 'Kimi API', 'Moonshot', 'Moonshot AI', 'Moonshot API', '月之暗面'],
  mistral: ['Mistral', 'Mistral AI', 'Mistral Vibe', 'Mistral Vibe CLI', 'Vibe', 'Vibe CLI', 'Mistral API', 'Le Chat', 'Mistral Le Chat'],
  perplexity: ['Perplexity', 'Perplexity AI', 'Perplexity API', 'Perplexity Comet', 'Comet', 'Comet Browser'],
  'meta-ai': ['Meta AI', 'Meta Llama', 'Llama', 'Llama API', 'Meta Llama API'],
  cohere: ['Cohere', 'Cohere API', 'Cohere Command', 'Cohere Command R', 'Cohere North'],
  openrouter: ['OpenRouter', 'OpenRouter API'],
  huggingface: ['Hugging Face', 'HF', 'HF CLI', 'Hugging Face CLI', 'Hugging Face Hub', 'Hugging Face Inference'],
  ollama: ['Ollama', 'Ollama CLI', 'Ollama API'],
  'lm-studio': ['LM Studio', 'LM Studio CLI', 'LM Studio API', 'LMS'],
  'nvidia-nim': ['NVIDIA NIM', 'NVIDIA', 'NIM', 'NVIDIA NIM API', 'NVIDIA AI'],
  replit: ['Replit', 'Replit Agent', 'Replit AI'],
  warp: ['Warp', 'Warp AI', 'Warp Agent', 'Warp CLI', 'Warp Terminal'],
  tabnine: ['Tabnine', 'Tabnine AI', 'Tabnine Agent'],
  'gitlab-duo': ['GitLab Duo', 'GitLab AI', 'GitLab Duo CLI', 'GitLab Duo Agent', 'GitLab Duo Agent Platform'],
  junie: ['Junie', 'JetBrains Junie', 'JetBrains AI', 'JetBrains AI Assistant', 'Junie CLI'],
  blackbox: ['BLACKBOX AI', 'Blackbox CLI', 'Blackbox AI CLI', 'Blackbox Agent'],
  lingma: ['通义灵码', 'Tongyi Lingma', 'Aliyun Lingma', 'Alibaba Lingma', 'Lingma CLI'],
  wenxin: ['文心', '文心一言', '文小言', 'ERNIE', 'ERNIE Bot', 'Baidu ERNIE', 'Baidu Wenxin', 'Baidu Qianfan', '百度千帆'],
  comate: ['Baidu Comate', '百度 Comate', '文心快码', '百度文心快码', 'Comate CLI', 'Comate IDE'],
  doubao: ['豆包', 'Doubao', 'Doubao API', 'ByteDance Doubao', '字节豆包', '火山方舟', 'Volcengine Ark'],
  coze: ['Coze', '扣子', 'Coze Studio', 'Coze API', 'Coze CLI', '扣子空间'],
  yuanbao: ['腾讯元宝', '元宝', 'Tencent Yuanbao', 'Hunyuan', 'Tencent Hunyuan', 'Hunyuan API', '腾讯混元', '混元'],
  stepfun: ['阶跃星辰', 'StepFun', 'StepFun API', 'StepFun Agent'],
  spark: ['讯飞星火', 'iFlytek', 'iFlytek Spark', 'SparkDesk', 'Spark API'],
  '01ai': ['零一万物', '01.AI', '01AI Yi', 'Yi', 'Yi API'],
  'azure-ai': ['Azure AI', 'Azure OpenAI', 'Azure AI Foundry', 'Microsoft Foundry', 'Azure AI API'],
  bedrock: ['Amazon Bedrock', 'AWS Bedrock', 'AWS Bedrock API'],
  watsonx: ['IBM watsonx', 'IBM watsonx.ai', 'watsonx.ai', 'watsonx API'],
  groq: ['Groq', 'GroqCloud', 'Groq API', 'Groq CLI'],
  manus: ['Manus', 'Manus AI', 'Manus API'],
  poe: ['Poe', 'Quora Poe', 'Poe API'],
  cherry: ['Cherry Studio', 'Cherry Studio CLI'],
  lobehub: ['LobeHub', 'LobeChat', 'Lobe Chat'],
  chatbox: ['Chatbox', 'Chatbox AI', 'Chatbox Desktop'],
  together: ['Together AI', 'Together API', 'Together AI API'],
  fireworks: ['Fireworks AI', 'Fireworks API', 'Fireworks AI API'],
  siliconflow: ['SiliconFlow', 'Silicon Flow API', '硅基流动'],
  codex: ['Codex', 'Codex CLI', 'Codex Desktop', 'Codex / ChatGPT', 'OpenAI Codex', 'ChatGPT', 'ChatGPT Desktop'],
  'openai-api': ['OpenAI API', 'OpenAI API 流式', 'OpenAI Platform', 'OpenAI Compatible API'],
  'claude-code': ['Claude Code', 'Claude Code CLI', 'Claude', 'Claude API', 'Anthropic', 'Anthropic API'],
  'gemini-cli': ['Gemini CLI', 'Gemini', 'Gemini API', 'Google Gemini', 'Google Gemini CLI', 'Gemini Code Assist', 'Google AI Studio', 'Vertex AI Gemini'],
  'deepseek-harness': ['DeepSeek Harness', 'DeepSeek Harness DSH', 'DeepSeek', 'DSH', 'DeepSeek API'],
  'mimo-harness': ['MiMo', 'MiMo Harness', 'MiMo CLI', 'MiMo API', 'Xiaomi MiMo', '小米 MiMo'],
  'qwen-code': ['Qwen Code', 'Qwen Code CLI', 'Qwen', 'Qwen CLI', 'Qwen API', 'DashScope', '阿里云百炼', '通义千问'],
  'copilot-cli': ['GitHub Copilot', 'GitHub Copilot CLI', 'Copilot', 'Microsoft Copilot', 'Copilot Chat'],
  'amazon-q': ['Amazon Q', 'Amazon Q CLI', 'Amazon Q Developer', 'AWS Q'],
  kiro: ['Kiro', 'Kiro CLI', 'AWS Kiro'],
  agy: ['Antigravity CLI', 'Antigravity CLI AGY', 'Google Antigravity CLI'],
  antigravity: ['Antigravity', 'Antigravity IDE', 'Google Antigravity'],
  codebuddy: ['CodeBuddy', 'CodeBuddy CLI', 'Tencent CodeBuddy', 'CodeBuddy IDE', '腾讯云 CodeBuddy'],
  opencode: ['OpenCode', 'OpenCode CLI', 'OpenCode Desktop'],
  aider: ['Aider', 'Aider CLI', 'Aider Chat'],
  cursor: ['Cursor', 'Cursor CLI', 'Cursor Agent', 'Cursor IDE'],
  windsurf: ['Windsurf', 'Windsurf IDE', 'Windsurf Editor'],
  trae: ['Trae', 'Trae IDE', 'Trae CN', 'Trae International'],
  devin: ['Devin', 'Devin CLI', 'Cognition Devin'],
  idea: ['IntelliJ IDEA', 'IntelliJ', 'JetBrains IntelliJ IDEA'],
  kilocode: ['Kilo Code', 'Kilo Code CLI', 'Kilo CLI'],
  cline: ['Cline', 'Cline CLI', 'Cline IDE'],
  'roo-code': ['Roo Code', 'Roo Code CLI', 'Roo Cline'],
  goose: ['Goose', 'Goose CLI', 'Block Goose'],
  amp: ['Amp', 'Amp CLI', 'Sourcegraph Amp'],
  droid: ['Factory Droid', 'Factory AI', 'Droid CLI', 'Factory CLI'],
  'continue-cli': ['Continue', 'Continue CLI', 'Continue.dev', 'Continue IDE'],
  auggie: ['Auggie', 'Augment Auggie', 'Augment Code', 'Augment CLI'],
  openhands: ['OpenHands', 'OpenHands CLI', 'OpenHands SDK'],
  vscode: ['VS Code', 'Visual Studio Code', 'VS Code Insider', 'VS Code Insiders'],
  zed: ['Zed', 'Zed Editor', 'Zed AI']
};

function normalizeHarnessMark(value) {
  return String(value || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
}

var HARNESS_MARK_KEYS = Object.create(null);
Object.keys(HARNESS_MARKS).forEach(function(id) {
  [id].concat(HARNESS_MARK_NAMES[id] || []).forEach(function(name) {
    HARNESS_MARK_KEYS[normalizeHarnessMark(name)] = id;
  });
});

function harnessMarkKey(value) {
  return HARNESS_MARK_KEYS[normalizeHarnessMark(value)] || '';
}

function harnessStatusKind(h) {
  if (!h.supportsExec) return 'ide';
  return h.available ? 'ready' : 'missing';
}

function harnessSelEnsure(items) {
  var sel = state.harnessSel;
  if (!sel) {
    try { sel = localStorage.getItem('allharness.cockpit.harnessSel') || localStorage.getItem('flow' + 'ops.cockpit.harnessSel') || ''; } catch (e) { sel = ''; }
  }
  if (!sel || !items.some(function(h) { return h.id === sel; })) {
    var avail = items.filter(function(h) { return h.available; });
    sel = ((avail[0] || items[0]) || {}).id || '';
  }
  state.harnessSel = sel;
  return sel;
}

// ============ Harness 详情增强：模型目录检索 + 置顶默认模型 + 本机上下文扫描 ============
// 为什么集中在本文件：page.py 的资源清单是手工维护的，新增文件要动别人认领的页面装配层；
// 而渲染性能优化（签名跳过 + 焦点保持）必须和 renderHarnessCatalog 同作用域配合。

var hdModels = Object.create(null);  // hid -> {at, pending, resp}
var hdCtx = Object.create(null);     // hid -> {at, pending, resp}
var hdUi = Object.create(null);      // hid -> 用户暂态输入（不进签名：DOM 即是真相）
var hdRoots = Object.create(null);   // hid -> {at, pending, resp} 手动导入的上下文根
var hdRev = 0;                       // 异步状态版本号：数据到达时 +1 触发重绘
var hdLastSig = '';
var hdStylesDone = false;
var HD_MODEL_TTL = 300000;           // 模型目录 5 分钟内复用，后端另有 60s 进程级缓存
var HD_CTX_TTL = 120000;             // 上下文扫描 2 分钟内复用，后端有 SWR 增量扫描
var HD_ROOTS_TTL = 300000;

function hdText(zh, en) { return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh; }

function hdU(id) {
  if (!hdUi[id]) hdUi[id] = {modelCustom: '', ctxPath: '', modelListOpen: false};
  return hdUi[id];
}

function hdEnsureStyles() {
  if (hdStylesDone) return;
  hdStylesDone = true;
  var css = [
    '.hd-sec{margin-top:12px;padding:11px 13px;border:1px solid var(--line);border-radius:11px;background:var(--glass-bg-2,rgba(148,163,184,.05))}',
    '.hd-sec-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:12px;font-weight:650;color:var(--ink-2)}',
    '.hd-sec-head .hd-spacer{flex:1}',
    '.hd-pin{position:relative;padding-left:10px}',
    '.hd-pin::before{content:"";position:absolute;left:0;top:3px;bottom:3px;width:3px;border-radius:2px;background:var(--accent);opacity:.85}',
    '.hd-cur{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;margin-top:8px}',
    '.hd-cur-model{font:650 13.5px/1.3 var(--mono);color:var(--ink);word-break:break-all}',
    '.hd-cur-none{font:550 12.5px/1.3 var(--sans);color:var(--dim)}',
    '.hd-mlist{margin-top:9px;display:flex;flex-direction:column;gap:4px;max-height:264px;overflow:auto}',
    '.hd-mrow{display:flex;align-items:center;gap:8px;padding:6px 9px;border:1px solid var(--line);border-radius:9px;background:transparent;cursor:pointer;font:inherit;text-align:left;width:100%;min-width:0;transition:border-color .12s,background .12s}',
    '.hd-mrow:hover{background:var(--item-hover,rgba(148,163,184,.08));border-color:var(--line-strong)}',
    '.hd-mrow.active{border-color:var(--accent);background:color-mix(in srgb,var(--accent) 10%,transparent)}',
    '.hd-mrow-dot{flex:0 0 auto;width:8px;height:8px;border-radius:50%;border:1.5px solid var(--dim);opacity:.7}',
    '.hd-mrow.active .hd-mrow-dot{background:var(--accent);border-color:var(--accent);opacity:1;box-shadow:0 0 6px var(--accent-glow,var(--accent))}',
    '.hd-mrow-id{font:600 12px/1.25 var(--mono);color:var(--ink);word-break:break-all}',
    '.hd-mrow-label{flex:1;min-width:0;font-size:11px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.hd-mrow-eff{display:flex;gap:3px;flex:0 0 auto}',
    '.hd-mrow-eff i{font:650 9.5px/1 var(--mono);font-style:normal;padding:2px 5px;border-radius:5px;border:1px solid var(--line);color:var(--dim)}',
    '.hd-mrow-eff i.def{color:var(--accent);border-color:var(--accent)}',
    '.hd-src{font-size:10.5px;color:var(--dim);margin-top:7px}',
    '.hd-inline-form{display:flex;gap:6px;margin-top:9px;align-items:center}',
    '.hd-inline-form input{flex:1;min-width:0}',
    '.hd-ctx-row{display:flex;align-items:center;gap:8px;padding:6px 8px;border:1px solid var(--line);border-radius:9px;margin-top:5px;min-width:0}',
    '.hd-ctx-row:hover{background:var(--item-hover,rgba(148,163,184,.08))}',
    '.hd-ctx-main{flex:1;min-width:0;cursor:pointer}',
    '.hd-ctx-title{font:600 12px/1.3 var(--sans);color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.hd-ctx-meta{font-size:10.5px;color:var(--dim);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.hd-ctx-acts{display:flex;gap:4px;flex:0 0 auto}',
    '.hd-tag-imported{font:650 9px/1 var(--mono);padding:2px 4px;border-radius:4px;background:var(--violet-soft,rgba(109,40,217,.12));color:var(--violet,#7c3aed);flex:0 0 auto}',
    '.hd-empty-mini{font-size:11.5px;color:var(--dim);padding:8px 2px 2px}',
    '.hd-scan-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--accent);animation:hdPulse 1.1s ease-in-out infinite}',
    '@keyframes hdPulse{0%,100%{opacity:.35}50%{opacity:1}}'
  ].join('\n');
  var st = document.createElement('style');
  st.id = 'hd-panel-styles';
  st.textContent = css;
  document.head.appendChild(st);
}

function hdAgo(ts) {
  var sec = Math.max(0, (Date.now() - Number(ts || 0) * 1000) / 1000);
  if (sec < 90) return hdText('刚刚', 'just now');
  var min = Math.floor(sec / 60);
  if (min < 60) return min + hdText(' 分钟前', 'm ago');
  var hr = Math.floor(min / 60);
  if (hr < 24) return hr + hdText(' 小时前', 'h ago');
  var day = Math.floor(hr / 24);
  if (day < 30) return day + hdText(' 天前', 'd ago');
  return new Date(Number(ts) * 1000).toISOString().slice(0, 10);
}

// ---- 模型目录：懒加载 + TTL 缓存 + 手动刷新；后端另有 60s 进程级缓存兜底 ----
function hdLoadModels(id, refresh) {
  var rec = hdModels[id];
  if (rec && rec.pending) return;
  if (!refresh && rec && rec.at && (Date.now() - rec.at) < HD_MODEL_TTL) return;
  hdModels[id] = {at: (rec && rec.at) || 0, pending: true, resp: rec && rec.resp};
  hdRev++;
  if (state.view === 'harnesses') renderHarnessCatalog();
  postBoard('harnesses/models', {harness: id, cwd: '', refresh: !!refresh}, 45000).then(function(res) {
    hdModels[id] = {
      at: Date.now(), pending: false,
      resp: res.ok ? (res.body || {}) : {ok: false, error: (res.body && res.body.error) || ('HTTP ' + res.status)}
    };
    hdRev++;
    if (state.view === 'harnesses') renderHarnessCatalog();
  });
}

function hdModelRows(resp) {
  var rows = ((resp && resp.models) || []).map(function(m) {
    return {
      id: String(m.id || m.model || ''),
      label: String(m.label || m.name || m.id || m.model || ''),
      efforts: m.efforts || [],
      defaultEffort: m.defaultEffort || ''
    };
  }).filter(function(m) { return !!m.id; });
  var seen = Object.create(null);
  return rows.filter(function(m) {
    if (seen[m.id]) return false;
    seen[m.id] = true;
    return true;
  });
}

function hdModelSourceLabel(src) {
  var map = {
    cli: hdText('CLI 实时目录', 'live CLI catalog'),
    ide: hdText('IDE 状态识别', 'IDE state'),
    state: hdText('客户端状态文件', 'client state file'),
    session: hdText('本地会话历史', 'local session history'),
    config: hdText('客户端配置文件', 'client config file'),
    aliases: hdText('官方别名目录', 'official alias catalog'),
    catalog: hdText('支持目录（账号权限由供应商验证）', 'supported catalog'),
    authRequired: hdText('客户端未登录', 'client not logged in'),
    unavailable: hdText('CLI 不可用', 'CLI unavailable'),
    empty: hdText('未探测到', 'none discovered')
  };
  return map[src] || src || '';
}

function hdRenderModelSec(d) {
  var id = d.id;
  var ui = hdU(id);
  var rec = hdModels[id] || {};
  var resp = rec.resp || {};
  var zh = state.lang !== 'en';
  var isOp = state.role === 'operator';
  var effective = (d.effectiveModel || '').trim();
  var configured = (d.configuredModel || '').trim();
  var rows = hdModelRows(resp);
  var canProbe = !!(d.available || d.supportsApiStream);
  var srcChip = '';
  var srcKey = d.modelSource || 'none';
  if (srcKey === 'manual') srcChip = '<span class="chip violet">' + hdText('手动置顶', 'pinned') + '</span>';
  else if (srcKey === 'openai-api') srcChip = '<span class="chip blue">OpenAI API</span>';
  else if (srcKey && srcKey !== 'none') srcChip = '<span class="chip blue">' + esc(t('harness.source' + srcKey.charAt(0).toUpperCase() + srcKey.slice(1)) || srcKey) + '</span>';
  if (d.modelIsFallback) srcChip += '<span class="chip warn">' + hdText('静态回退', 'static fallback') + '</span>';

  var curHtml = effective
    ? '<span class="hd-cur-model">' + esc(effective) + '</span>' + srcChip +
      (d.configuredEffort ? '<span class="chip">' + esc(d.configuredEffort) + '</span>' : '')
    : '<span class="hd-cur-none">' + hdText('未置顶 — 由客户端默认模型接管', 'not pinned — client default in charge') + '</span>' + srcChip;

  var headRight = '';
  if (canProbe && isOp) {
    headRight = '<button type="button" class="btn sm" data-hd-models-refresh="' + esc(id) + '"' + (rec.pending ? ' disabled' : '') + '>' +
      (rec.pending ? hdText('检索中…', 'Scanning…') : hdText('重新检索', 'Rescan')) + '</button>';
  }

  var bodyHtml = '';
  if (!canProbe) {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('CLI 未就位：安装或指定路径后可检索其真实可用模型。', 'CLI not available: install or set its path to scan real models.') + '</div>';
  } else if (!isOp) {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('检索可用模型需要 operator 权限。', 'Operator role required to scan models.') + '</div>';
  } else if (rec.pending && !rows.length) {
    bodyHtml = '<div class="hd-empty-mini"><span class="hd-scan-dot"></span> ' + hdText('正在向客户端检索可用模型（可能耗时几秒）…', 'Scanning client for available models…') + '</div>';
  } else if (resp.error && !rows.length) {
    bodyHtml = '<div class="hd-empty-mini red-text">' + esc(resp.error) + '</div>';
  } else if (rows.length) {
    var defaultLbl = (d.detectedModel || d.defaultModel || '').trim();
    var rowsHtml = '';
    // 第一行固定是「客户端默认」：清空手动置顶，让客户端自己决定。
    var isDefaultActive = !configured;
    rowsHtml += '<button type="button" class="hd-mrow' + (isDefaultActive ? ' active' : '') + '" data-hd-setmodel="' + esc(id) + '" data-hd-model="" title="' + esc(hdText('清除手动置顶，由客户端默认模型接管', 'Clear pin; client default takes over')) + '">' +
      '<span class="hd-mrow-dot"></span><span class="hd-mrow-id">' + hdText('客户端默认', 'Client default') + (defaultLbl ? ' · ' + esc(short(defaultLbl, 28)) : '') + '</span>' +
      '<span class="hd-mrow-label">' + hdText('推荐：跟随客户端官方更新', 'recommended: follows vendor updates') + '</span></button>';
    rowsHtml += rows.slice(0, 60).map(function(m) {
      var active = configured && configured === m.id;
      var eff = (m.efforts || []).slice(0, 4).map(function(e) {
        var eid = typeof e === 'string' ? e : e.id;
        return '<i class="' + (m.defaultEffort && eid === m.defaultEffort ? 'def' : '') + '">' + esc(eid) + '</i>';
      }).join('');
      var lbl = m.label !== m.id ? m.label : '';
      return '<button type="button" class="hd-mrow' + (active ? ' active' : '') + '" data-hd-setmodel="' + esc(id) + '" data-hd-model="' + esc(m.id) + '" title="' + esc(m.id) + '">' +
        '<span class="hd-mrow-dot"></span><span class="hd-mrow-id">' + esc(short(m.id, 34)) + '</span>' +
        (lbl ? '<span class="hd-mrow-label">' + esc(short(lbl, 40)) + '</span>' : '<span class="hd-mrow-label"></span>') +
        (eff ? '<span class="hd-mrow-eff">' + eff + '</span>' : '') +
        '</button>';
    }).join('');
    if (rows.length > 60) {
      rowsHtml += '<div class="hd-empty-mini">' + hdText('……共 ' + rows.length + ' 个，仅显示前 60 个；可用自定义输入精确指定', '…' + rows.length + ' total, first 60 shown; use custom input') + '</div>';
    }
    bodyHtml = '<div class="hd-mlist">' + rowsHtml + '</div>';
  } else if (rec.at) {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('未检索到可用模型目录，可手动输入模型 ID 置顶。', 'No catalog discovered; enter a model ID manually.') + '</div>';
  } else {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('尚未检索。', 'Not scanned yet.') + '</div>';
  }

  var customForm = isOp
    ? '<div class="hd-inline-form"><input data-hd-custom-model="' + esc(id) + '" value="' + esc(ui.modelCustom) + '" placeholder="' + esc(hdText('自定义模型 ID，回车置顶', 'custom model ID, Enter to pin')) + '">' +
      '<button type="button" class="btn sm primary" data-hd-save-custom="' + esc(id) + '">' + hdText('置顶', 'Pin') + '</button></div>'
    : '';

  var srcLine = '';
  var meta = [];
  if (resp.version) meta.push(esc(resp.version));
  if (resp.modelCatalogSource) meta.push(esc(hdModelSourceLabel(resp.modelCatalogSource)));
  if (rec.at) meta.push(hdText('检索于 ', 'scanned ') + new Date(rec.at).toTimeString().slice(0, 8));
  if (meta.length) srcLine = '<div class="hd-src">' + meta.join(' · ') + '</div>';

  return '<div class="hd-sec hd-pin">' +
    '<div class="hd-sec-head"><span>' + hdText('接入模型（置顶默认）', 'Access model (pinned default)') + '</span><span class="hd-spacer"></span>' + headRight + '</div>' +
    '<div class="hd-cur">' + curHtml + '</div>' +
    bodyHtml + customForm + srcLine +
    '</div>';
}

function hdSetModel(id, model) {
  postBoard('harnesses/config', {harness: id, model: model, agent: operator()}, 15000).then(function(res) {
    var b = res.body || {};
    if (res.ok && b.ok) {
      if (b.items) state.harnesses.items = b.items;
      hdRev++;
      renderHarnessCatalog();
      if (typeof renderWorkbench === 'function') renderWorkbench();
      logOp((model ? hdText('已置顶接入模型: ', 'Pinned access model: ') + model : hdText('已恢复客户端默认模型', 'Client default restored')) + ' · ' + id);
    } else {
      logOp((b.error || ('HTTP ' + res.status)), true);
    }
  });
}

// ---- 本机上下文：chat/sources 按 harness 过滤，后端 SWR + 增量扫描，前端 TTL 缓存 ----
// 目录 id 与扫描行 harness 值一致（claude-code/codex/devin/opencode/antigravity/agy/
// deepseek-harness/workbuddy/codebuddy/trae/gemini-cli/aider）；不在表里的客户端没有已知存储格式。
var HD_SCANNABLE = {
  'codex': 1, 'claude-code': 1, 'devin': 1, 'opencode': 1, 'antigravity': 1, 'agy': 1,
  'deepseek-harness': 1, 'workbuddy': 1, 'codebuddy': 1, 'trae': 1, 'gemini-cli': 1, 'aider': 1
};

function hdLoadCtx(id, force) {
  var rec = hdCtx[id];
  if (rec && rec.pending) return;
  if (!force && rec && rec.at && (Date.now() - rec.at) < HD_CTX_TTL) return;
  hdCtx[id] = {at: (rec && rec.at) || 0, pending: true, resp: rec && rec.resp};
  hdRev++;
  if (state.view === 'harnesses') renderHarnessCatalog();
  fetchJson('/_board/api/chat/sources?harness=' + encodeURIComponent(id) + '&limit=8', {headers: headers()}, 15000).then(function(res) {
    hdCtx[id] = {
      at: Date.now(), pending: false,
      resp: res.ok ? (res.body || {}) : {ok: false, error: (res.body && res.body.error) || ('HTTP ' + res.status)}
    };
    hdRev++;
    if (state.view === 'harnesses') renderHarnessCatalog();
  }).catch(function() {
    hdCtx[id] = {at: Date.now(), pending: false, resp: {ok: false, error: hdText('网络错误', 'network error')}};
    hdRev++;
    if (state.view === 'harnesses') renderHarnessCatalog();
  });
}

// 手动导入的扫描目录：列表随 GET context/index 的 scanRoots 下发（服务端有索引缓存，
// 代价低）；登记/移除走 POST context/scan-root，后台重建索引后会话经原生管线自动出现。
function hdLoadRoots(id, force) {
  var rec = hdRoots[id];
  if (rec && rec.pending) return;
  if (!force && rec && rec.at && (Date.now() - rec.at) < HD_ROOTS_TTL) return;
  hdRoots[id] = {at: (rec && rec.at) || 0, pending: true, resp: rec && rec.resp};
  fetchJson('/_board/api/context/index', {headers: headers()}, 20000).then(function(res) {
    var body = res.body || {};
    hdRoots[id] = {
      at: Date.now(), pending: false,
      resp: res.ok ? {ok: true, items: body.scanRoots || []} : {ok: false, error: (body && body.error) || ('HTTP ' + res.status)}
    };
    hdRev++;
    if (state.view === 'harnesses') renderHarnessCatalog();
  }).catch(function() {
    hdRoots[id] = {at: Date.now(), pending: false, resp: {ok: false, error: hdText('网络错误', 'network error')}};
    hdRev++;
    if (state.view === 'harnesses') renderHarnessCatalog();
  });
}

// 登记后索引在后台重建：延迟两轮刷新，让新扫描到的会话自动浮出。
function hdScheduleCtxRebuild(id) {
  [3500, 9000].forEach(function(ms) {
    setTimeout(function() {
      if (state.view !== 'harnesses') return;
      delete hdCtx[id];
      hdLoadCtx(id, true);
      hdLoadRoots(id, true);
    }, ms);
  });
}

function hdScanHarnessParam(id) {
  return /^(codex|claude|claude-code|antigravity|agy)$/.test(id) ? id : 'auto';
}

function hdImportCtxPath(id) {
  var ui = hdU(id);
  var path = (ui.ctxPath || '').trim();
  if (!path) {
    logOp(hdText('请先输入上下文目录路径', 'Enter a context directory path first'), true);
    return;
  }
  var rec = hdRoots[id] || {};
  if (rec.importing) return;
  hdRoots[id] = {at: rec.at || 0, pending: false, resp: rec.resp, importing: true};
  hdRev++;
  renderHarnessCatalog();
  postBoard('context/scan-root', {action: 'add', rootPath: path, harness: hdScanHarnessParam(id), actor: operator()}, 25000).then(function(res) {
    var b = res.body || {};
    if (res.ok && b.ok) {
      hdRoots[id] = {at: Date.now(), pending: false, importing: false, resp: {ok: true, items: b.scanRoots || []}};
      hdU(id).ctxPath = '';
      delete hdCtx[id];
      logOp((b.message || hdText('扫描目录已登记，正在后台重建上下文索引', 'Scan root registered, rebuilding index')) + ' · ' + id);
      hdScheduleCtxRebuild(id);
    } else {
      hdRoots[id] = {at: rec.at || 0, pending: false, importing: false, resp: rec.resp};
      // 404 = 网关进程还没加载扫描目录端点（后端 lane 发布后自愈），给用户一句人话而不是裸状态码。
      logOp((b.error || (res.status === 404
        ? hdText('扫描目录服务尚未随网关发布生效，稍后自动可用', 'Scan-root service not live on gateway yet; available after backend deploy')
        : ('HTTP ' + res.status))), true);
    }
    hdRev++;
    renderHarnessCatalog();
  });
}

function hdRemoveCtxRoot(id, rootId) {
  postBoard('context/scan-root', {action: 'remove', id: rootId, actor: operator()}, 15000).then(function(res) {
    var b = res.body || {};
    if (res.ok && b.ok) {
      hdRoots[id] = {at: Date.now(), pending: false, resp: {ok: true, items: b.scanRoots || []}};
      delete hdCtx[id];
      hdLoadCtx(id, true);
      logOp(hdText('已移除扫描目录', 'Scan root removed') + ' · ' + id);
    } else {
      logOp((b.error || ('HTTP ' + res.status)), true);
    }
    hdRev++;
    if (state.view === 'harnesses') renderHarnessCatalog();
  });
}

function hdRenderCtxSec(d) {
  var id = d.id;
  var ui = hdU(id);
  var rec = hdCtx[id] || {};
  var rootsRec = hdRoots[id] || {};
  var resp = rec.resp || {};
  var isOp = state.role === 'operator';
  var scannable = !!HD_SCANNABLE[id];
  // 扫描目录导入的会话经原生管线回流到 chat/sources，无须前端合并；
  // custom_scan 来源的行带 IMPORT 标记，便于区分本机原生存储与手动登记目录。
  var items = (resp.items || []).slice(0, 8);
  var total = num(resp.total) || items.length;

  var headRight = '';
  if (scannable && isOp) {
    headRight = '<button type="button" class="btn sm" data-hd-ctx-refresh="' + esc(id) + '"' + (rec.pending ? ' disabled' : '') + '>' +
      (rec.pending ? hdText('扫描中…', 'Scanning…') : hdText('重新扫描', 'Rescan')) + '</button>';
  }
  var summary = '';
  if (rec.at && !rec.pending) {
    summary = '<span class="dim" style="font-weight:400">' + (total ? hdText('扫描到 ', 'found ') + total + hdText(' 个会话', ' sessions') : hdText('未发现会话', 'no sessions')) + '</span>';
  }

  var bodyHtml = '';
  if (!scannable) {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('该客户端的会话存储格式暂未接入扫描；可在下方登记其会话目录手动导入。', 'This client storage format is not auto-scanned yet; register its session directory below.') + '</div>';
  } else if (!isOp) {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('查看本机上下文需要 operator 权限。', 'Operator role required.') + '</div>';
  } else if (rec.pending && !items.length) {
    bodyHtml = '<div class="hd-empty-mini"><span class="hd-scan-dot"></span> ' + hdText('正在扫描该客户端的本机会话存储…', 'Scanning local session storage…') + '</div>';
  } else if (resp.error && !items.length) {
    bodyHtml = '<div class="hd-empty-mini red-text">' + esc(resp.error) + '</div>';
  } else if (items.length) {
    bodyHtml = items.map(function(it) {
      var title = it.title || it.sourceId || it.key || '';
      var metaBits = [];
      if (num(it.messageCount)) metaBits.push(num(it.messageCount) + hdText(' 条', ' msgs'));
      if (it.updatedTs) metaBits.push(hdAgo(it.updatedTs));
      if (it.model) metaBits.push(esc(short(it.model, 18)));
      var cwd = it.cwd ? esc(short(it.cwd, 46)) : '';
      var imported = it.sourceType === 'custom_scan' || String(it.key || '').indexOf('custom_scan:') === 0;
      var importTag = imported ? '<span class="hd-tag-imported" title="' + esc(it.scanRootLabel || it.scanRootPath || '') + '">IMPORT</span> ' : '';
      return '<div class="hd-ctx-row" data-hd-ctx-key="' + esc(it.key || '') + '">' +
        '<div class="hd-ctx-main" data-hd-ctx-open="' + esc(it.key || '') + '" title="' + esc(title) + '">' +
          '<div class="hd-ctx-title">' + importTag + esc(short(title, 52)) + '</div>' +
          '<div class="hd-ctx-meta">' + metaBits.join(' · ') + (cwd ? ' · ' + cwd : '') + '</div>' +
        '</div>' +
        '<div class="hd-ctx-acts">' +
          '<button type="button" class="btn sm" data-hd-ctx-open="' + esc(it.key || '') + '">' + hdText('查看', 'View') + '</button>' +
          '<button type="button" class="btn sm" data-hd-ctx-handoff="' + esc(it.key || '') + '" title="' + esc(hdText('加入 AI 对话交接池', 'Attach to handoff pool')) + '">' + hdText('交接', 'Handoff') + '</button>' +
        '</div>' +
      '</div>';
    }).join('');
    if (total > items.length) {
      bodyHtml += '<div class="hd-empty-mini">' + hdText('……共 ' + total + ' 个会话，更多见「AI 对话交接」页', '…' + total + ' total, more in AI Chat Handoff') + '</div>';
    }
  } else if (rec.at) {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('该客户端在本机没有扫描到会话存储；可用下方导入指定路径。', 'No local sessions found; import a path below.') + '</div>';
  } else {
    bodyHtml = '<div class="hd-empty-mini">' + hdText('尚未扫描。', 'Not scanned yet.') + '</div>';
  }

  // 已登记的扫描目录：与本 harness 相关（格式匹配或 auto 自动探测）的展示在面板内。
  var rootsRows = '';
  var rootsAll = (rootsRec.resp && rootsRec.resp.items) || [];
  var roots = rootsAll.filter(function(r) {
    var h = String(r.harness || 'auto').toLowerCase();
    return h === id || h === 'auto' || h === 'custom' || h === 'generic' || h === 'jsonl';
  });
  if (roots.length) {
    rootsRows = roots.map(function(r) {
      var scanTs = r.lastScanAt ? new Date(String(r.lastScanAt).replace(' ', 'T')).getTime() / 1000 : 0;
      var scanMeta = num(r.lastScanCount) + hdText(' 个会话', ' sessions') +
        (scanTs && !isNaN(scanTs) ? ' · ' + hdAgo(scanTs) : '');
      return '<div class="hd-ctx-row"><div class="hd-ctx-main"><div class="hd-ctx-title"><span class="hd-tag-imported">ROOT</span> ' + esc(short(r.rootPath || '', 60)) + '</div>' +
        '<div class="hd-ctx-meta">' + scanMeta + (r.lastError ? ' · <span class="red-text">' + esc(short(r.lastError, 40)) + '</span>' : '') + '</div></div>' +
        '<div class="hd-ctx-acts"><button type="button" class="btn sm red" data-hd-ctx-rmroot="' + esc(id) + '" data-hd-root-id="' + esc(r.id || '') + '">' + hdText('移除', 'Remove') + '</button></div></div>';
    }).join('');
  }

  var importForm = isOp
    ? '<div class="hd-inline-form"><input data-hd-ctx-path="' + esc(id) + '" value="' + esc(ui.ctxPath) + '" placeholder="' + esc(hdText('会话存储目录绝对路径，回车登记扫描', 'absolute session directory path, Enter to scan')) + '">' +
      '<button type="button" class="btn sm" data-hd-ctx-browse="' + esc(id) + '">' + hdText('浏览', 'Browse') + '</button>' +
      '<button type="button" class="btn sm primary" data-hd-ctx-import="' + esc(id) + '"' + (rootsRec.importing ? ' disabled' : '') + '>' + (rootsRec.importing ? hdText('登记中…', 'Adding…') : hdText('导入', 'Import')) + '</button></div>'
    : '';

  return '<div class="hd-sec">' +
    '<div class="hd-sec-head"><span>' + hdText('本机上下文（智能扫描）', 'Local context (smart scan)') + '</span>' + summary + '<span class="hd-spacer"></span>' + headRight + '</div>' +
    bodyHtml + rootsRows + importForm +
    '</div>';
}

function hdScheduleAutoload(d) {
  if (!d || state.role !== 'operator') return;
  setTimeout(function() {
    // 仍在同一选中项上才发起，避免快速切换时浪费探测进程
    if (state.harnessSel !== d.id) return;
    if ((d.available || d.supportsApiStream) && !hdModels[d.id]) hdLoadModels(d.id, false);
    if (HD_SCANNABLE[d.id] && !hdCtx[d.id]) hdLoadCtx(d.id, false);
    if (!hdRoots[d.id]) hdLoadRoots(d.id, false);
  }, 30);
}

function hdSigAux() {
  // 这些外部可变对象影响渲染但调用方不知道 hdRev；体量很小，直接进签名。
  var parts = [];
  try { parts.push(JSON.stringify(cliUpdates || {})); } catch (e) {}
  try { parts.push(JSON.stringify(cliInstalls || {})); } catch (e) {}
  try { parts.push(JSON.stringify(cliLogins || {})); } catch (e) {}
  try { parts.push(JSON.stringify(cliCheckingUpdates || {})); } catch (e) {}
  try { parts.push(JSON.stringify(cliUpdateJobs || {})); } catch (e) {}
  return parts.join('|');
}

function hdCatalogSig(items, sel) {
  var sig = items.map(function(h) {
    return [h.id, h.available ? 1 : 0, h.effectiveModel || '', h.configuredModel || '', h.configuredEffort || '',
      h.resolvedPath || '', h.ideRunning ? 1 : 0, h.detectedModel || '',
      (h.update && h.update.status) || '', (h.installJob && h.installJob.status) || '', (h.updateJob && h.updateJob.status) || ''].join('~');
  }).join('^');
  return [sel, state.role, state.lang, hdRev, sig, hdSigAux()].join('#');
}

function hdPreserveFocus(box, rewrite) {
  // 签名未命中时不得不重建 innerHTML：记住焦点控件与光标，重建后原样恢复，
  // 输入中的路径/模型 ID 不会因为后台看板刷新而被夺走焦点。
  var active = document.activeElement;
  var key = null, start = 0, end = 0;
  if (active && box.contains(active) && active.getAttribute) {
    key = active.getAttribute('data-hd-custom-model') ? ('cm:' + active.getAttribute('data-hd-custom-model'))
      : active.getAttribute('data-hd-ctx-path') ? ('cp:' + active.getAttribute('data-hd-ctx-path'))
      : active.getAttribute('data-cli-path') ? ('xp:' + active.getAttribute('data-cli-path'))
      : null;
    if (key && typeof active.selectionStart === 'number') {
      start = active.selectionStart;
      end = active.selectionEnd;
    }
  }
  rewrite();
  if (!key) return;
  var sel = key.slice(0, 3) === 'cm:' ? '[data-hd-custom-model="' + key.slice(3) + '"]'
    : key.slice(0, 3) === 'cp:' ? '[data-hd-ctx-path="' + key.slice(3) + '"]'
    : '[data-cli-path="' + key.slice(3) + '"]';
  var el = box.querySelector(sel);
  if (el) {
    el.focus();
    try { el.setSelectionRange(start, end); } catch (e) {}
  }
}

function loadCachedHarnesses() {
  try {
    var raw = localStorage.getItem('allharness.cockpit.harnesses.v1') || localStorage.getItem('flow' + 'ops.cockpit.harnesses.v1');
    if (!raw) return null;
    var parsed = JSON.parse(raw);
    if (parsed && Array.isArray(parsed.items) && parsed.items.length) return parsed;
  } catch (e) {}
  return null;
}

function saveCachedHarnesses(h) {
  try {
    if (h && Array.isArray(h.items) && h.items.length) {
      localStorage.setItem('allharness.cockpit.harnesses.v1', JSON.stringify(h));
    }
  } catch (e) {}
}

function renderHarnessCatalog() {
  var items = (state.harnesses && state.harnesses.items) || [];
  $('nb-harnesses').textContent = items.filter(function(x) { return x.available; }).length;
  var metaEl = $('harness-probe-meta');
  if (metaEl) {
    var probedAt = (state.harnesses && state.harnesses.probedAt) || '';
    metaEl.textContent = probedAt ? t('harness.cachedAt', { time: probedAt }) : '';
  }
  var box = $('harness-catalog');
  if (!box) return;
  hdEnsureStyles();
  if (!items.length) { box.innerHTML = '<div class="empty">' + esc(t('harness.empty')) + '</div>'; hdLastSig = ''; return; }
  var sel = harnessSelEnsure(items);

  // 渲染签名：看板每几秒刷一次，签名不变就完全不碰 DOM——
  // 这是「智能优化」的核心：输入不丢焦点、滚动不跳、CPU 开销近乎零。
  var sig = hdCatalogSig(items, sel);
  if (sig === hdLastSig && box.childElementCount > 0) return;

  var d = null;
  for (var i = 0; i < items.length; i++) { if (items[i].id === sel) { d = items[i]; break; } }

  hdPreserveFocus(box, function() {
    var tabs = items.map(function(h) {
      var kind = harnessStatusKind(h);
      var mLabel = harnessModel(h) || (h.supportsExec ? (h.available ? t('harness.cliReady') : t('harness.notFound')) : t('harness.ideHandoff'));
      return '<button type="button" class="hc-tab' + (h.id === sel ? ' active' : '') + '" data-harness-sel="' + esc(h.id) + '"' +
        ' title="' + esc(h.id) + ' · ' + esc(harnessModel(h) || t('harness.modelNone')) + '">' +
        '<div class="hc-tab-top"><span class="hc-dot ' + kind + '" aria-hidden="true"></span>' +
        harnessBadgeHtml(h.id, {label: h.label, compact: true}) + '</div>' +
        '<div class="hc-tab-sub mono dim">' + esc(short(mLabel, 22)) + '</div>' +
        '</button>';
    }).join('');

    if (!d) { box.innerHTML = '<div class="hc-tabs">' + tabs + '</div>'; return; }

    var stChip = d.supportsExec
      ? (d.available ? '<span class="chip green">' + t('harness.cliReady') + '</span>' : '<span class="chip">' + t('harness.notFound') + '</span>')
      : '<span class="chip blue">' + t('harness.ideHandoff') + '</span>';
    var customChip = d.custom ? '<span class="chip violet">CUSTOM</span>' : '';
    var removeBtn = (d.custom && state.role === 'operator')
      ? '<button type="button" class="btn sm red" data-harness-remove="' + esc(d.id) + '">' + (state.lang === 'zh' ? '移除' : 'Remove') + '</button>' : '';
    var apiCfgBtn = (d.supportsApiStream || d.id === 'openai-api')
      ? '<button type="button" class="btn sm primary" id="btn-config-openai-api">' + gatewayIcon('model') + (state.lang === 'zh' ? '配置 OpenAI 兼容 API 模型' : 'Configure OpenAI API Models') + '</button>'
      : '';
    var detail =
      '<div class="hc-detail">' +
        '<div class="hc-detail-head">' +
          '<div class="hc-detail-id">' + harnessBadgeHtml(d.id, {label: d.label}) + '<span class="dim mono hc-detail-sub">' + esc(d.id) + '</span></div>' +
          '<div class="hc-detail-chips">' + customChip + stChip + removeBtn + '</div>' +
        '</div>' +
        hdRenderModelSec(d) +
        (d.description ? '<div class="hc-desc">' + esc(d.description) + '</div>' : '') +
        '<div class="dim mono hc-path" title="' + esc(d.resolvedPath || d.ideExecutable || d.binary || '') + '">' +
          esc(d.resolvedPath || d.ideExecutable || d.binary || 'Handoff / Context Bridge') + '</div>' +
        '<div class="hc-actions">' + apiCfgBtn + (cliSetupAvailable ? cliCatalogActions(d) : '') + '</div>' +
        hdRenderCtxSec(d) +
      '</div>';

    box.innerHTML = '<div class="hc-tabs" role="tablist">' + tabs + '</div>' + detail;
  });
  hdLastSig = sig;

  if (d) hdScheduleAutoload(d);
}

function openAddHarnessModal() {
  var zh = state.lang === 'zh';
  var body =
    '<div class="form-grid">' +
      '<div class="field"><label>' + (zh ? '显示名称' : 'Display name') + '</label><input id="hc-add-label" placeholder="Qwen Code CLI / My Agent"></div>' +
      '<div class="field"><label>' + (zh ? '类型' : 'Kind') + '</label><select id="hc-add-kind"><option value="cli">CLI Executor</option><option value="ide">IDE / Editor</option></select></div>' +
      '<div class="field full"><label>' + (zh ? '可执行文件路径或命令名' : 'Executable path or command') + '</label><input id="hc-add-bin" placeholder="C:\\Users\\...\\qwen.exe 或 PATH 中的命令名（如 qwen）"></div>' +
      '<div class="field"><label>' + (zh ? '标识 ID（可选，自动生成）' : 'ID (optional)') + '</label><input id="hc-add-id" placeholder="qwen-code"></div>' +
      '<div class="field"><label>' + (zh ? '默认模型（可选）' : 'Default model (optional)') + '</label><input id="hc-add-model" placeholder="qwen3-coder-plus"></div>' +
      '<div class="field full"><label>' + (zh ? '描述（可选）' : 'Description (optional)') + '</label><input id="hc-add-desc" placeholder="' + (zh ? '自定义本地 CLI 执行器' : 'Custom local CLI harness') + '"></div>' +
      '<div class="field full"><label style="display:flex;gap:7px;align-items:center"><input type="checkbox" id="hc-add-acp"> ' + (zh ? '支持 ACP 多轮对话协议（acp 子命令）' : 'Supports ACP persistent chat (acp subcommand)') + '</label></div>' +
    '</div>';
  openModal(zh ? '手动导入自定义 CLI / Harness' : 'Add Custom CLI / Harness', body, function() {
    var label = ($('hc-add-label').value || '').trim();
    var bin = ($('hc-add-bin').value || '').trim();
    if (!bin) { logOp(zh ? '请填写可执行文件路径或命令名' : 'Executable path or command is required', true); return false; }
    postBoard('harnesses/add', {
      label: label, binaryPath: bin, id: ($('hc-add-id').value || '').trim(),
      kind: $('hc-add-kind').value, defaultModel: ($('hc-add-model').value || '').trim(),
      description: ($('hc-add-desc').value || '').trim(), supportsAcp: $('hc-add-acp').checked
    }).then(function(res) {
      var b = res.body || {};
      if (res.ok && b.ok) {
        if (b.items) state.harnesses = {items: b.items};
        state.harnessSel = b.harnessId || state.harnessSel;
        renderHarnessCatalog(); renderWorkbench();
        logOp(b.message || (zh ? '自定义 CLI 已导入' : 'Custom CLI added'));
      } else {
        logOp(b.error || ('HTTP ' + res.status), true);
      }
    });
  }, zh ? '验证并导入' : 'Verify & Import', true);
}

function harnessCatalogBind() {
  var addBtn = $('btn-add-harness');
  if (addBtn) addBtn.addEventListener('click', openAddHarnessModal);
  document.addEventListener('click', function(ev) {
    var rm = ev.target && ev.target.closest ? ev.target.closest('[data-harness-remove]') : null;
    if (rm) {
      var rid = rm.getAttribute('data-harness-remove');
      postBoard('harnesses/remove', {id: rid}).then(function(res) {
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (b.items) state.harnesses = {items: b.items};
          state.harnessSel = '';
          renderHarnessCatalog(); renderWorkbench();
          logOp(state.lang === 'zh' ? '已移除自定义 CLI' : 'Custom CLI removed');
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      });
      return;
    }
    // ---- 模型目录：点击行置顶 / 重新检索 / 自定义置顶 ----
    var setm = ev.target && ev.target.closest ? ev.target.closest('[data-hd-setmodel]') : null;
    if (setm) {
      hdSetModel(setm.getAttribute('data-hd-setmodel'), setm.getAttribute('data-hd-model') || '');
      return;
    }
    var mrefresh = ev.target && ev.target.closest ? ev.target.closest('[data-hd-models-refresh]') : null;
    if (mrefresh) {
      hdLoadModels(mrefresh.getAttribute('data-hd-models-refresh'), true);
      return;
    }
    var saveCustom = ev.target && ev.target.closest ? ev.target.closest('[data-hd-save-custom]') : null;
    if (saveCustom) {
      var scid = saveCustom.getAttribute('data-hd-save-custom');
      var val = (hdU(scid).modelCustom || '').trim();
      if (!val) {
        logOp(hdText('请先输入模型 ID', 'Enter a model ID first'), true);
        return;
      }
      hdSetModel(scid, val);
      return;
    }
    // ---- 上下文：扫描 / 查看 / 交接 / 导入 / 移除 ----
    var crefresh = ev.target && ev.target.closest ? ev.target.closest('[data-hd-ctx-refresh]') : null;
    if (crefresh) {
      hdLoadCtx(crefresh.getAttribute('data-hd-ctx-refresh'), true);
      return;
    }
    var copen = ev.target && ev.target.closest ? ev.target.closest('[data-hd-ctx-open]') : null;
    if (copen && !ev.target.closest('[data-hd-ctx-handoff]')) {
      var openKey = copen.getAttribute('data-hd-ctx-open');
      if (openKey && typeof window.ciOpenFullContextModal === 'function') {
        window.ciOpenFullContextModal(openKey);
      }
      return;
    }
    var chandoff = ev.target && ev.target.closest ? ev.target.closest('[data-hd-ctx-handoff]') : null;
    if (chandoff) {
      var hkey = chandoff.getAttribute('data-hd-ctx-handoff');
      if (hkey && typeof cgAttachSource === 'function') {
        cgAttachSource(hkey);
        logOp(hdText('已加入交接池，可在「AI 对话交接」页发送', 'Attached — send it from AI Chat Handoff'));
      } else if (hkey) {
        logOp(hdText('交接池不可用（请先打开 AI 对话交接页）', 'Handoff pool unavailable'), true);
      }
      return;
    }
    var cimport = ev.target && ev.target.closest ? ev.target.closest('[data-hd-ctx-import]') : null;
    if (cimport) {
      hdImportCtxPath(cimport.getAttribute('data-hd-ctx-import'));
      return;
    }
    var cbrowse = ev.target && ev.target.closest ? ev.target.closest('[data-hd-ctx-browse]') : null;
    if (cbrowse) {
      var bid = cbrowse.getAttribute('data-hd-ctx-browse');
      if (typeof openFolderPicker === 'function') {
        openFolderPicker((hdU(bid).ctxPath || '').trim(), {
          mode: 'project',
          onPick: function(p) {
            hdU(bid).ctxPath = p;
            hdRev++;
            renderHarnessCatalog();
          }
        });
      }
      return;
    }
    var crm = ev.target && ev.target.closest ? ev.target.closest('[data-hd-ctx-rmroot]') : null;
    if (crm) {
      hdRemoveCtxRoot(crm.getAttribute('data-hd-ctx-rmroot'), crm.getAttribute('data-hd-root-id') || '');
      return;
    }
    var el = ev.target && ev.target.closest ? ev.target.closest('[data-harness-sel]') : null;
    if (!el) return;
    state.harnessSel = el.getAttribute('data-harness-sel');
    try { localStorage.setItem('allharness.cockpit.harnessSel', state.harnessSel); } catch (e) {}
    renderHarnessCatalog();
  });
  document.addEventListener('input', function(ev) {
    if (!ev.target || !ev.target.getAttribute) return;
    var cm = ev.target.getAttribute('data-hd-custom-model');
    if (cm) { hdU(cm).modelCustom = ev.target.value; return; }
    var cp = ev.target.getAttribute('data-hd-ctx-path');
    if (cp) { hdU(cp).ctxPath = ev.target.value; }
  });
  document.addEventListener('keydown', function(ev) {
    if (!ev.target || !ev.target.getAttribute || ev.key !== 'Enter') return;
    var cm = ev.target.getAttribute('data-hd-custom-model');
    if (cm) {
      var val = (hdU(cm).modelCustom || '').trim();
      if (val) hdSetModel(cm, val);
      return;
    }
    var cp = ev.target.getAttribute('data-hd-ctx-path');
    if (cp) hdImportCtxPath(cp);
  });
}
