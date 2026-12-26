export default function Gateway() {
  return <svg viewBox="0 -20 320 220" width="320" aria-hidden="true">
    <defs>
      <linearGradient id="rim"><stop stopColor="#7eeaff"/><stop offset=".46" stopColor="#2867eb"/><stop offset=".5" stopColor="#1541ba"/><stop offset="1" stopColor="#368bff"/></linearGradient>
      <linearGradient id="face" x2=".8" y2="1"><stop stopColor="#c4ffff"/><stop offset=".55" stopColor="#3abfff"/><stop offset="1" stopColor="#1757f2"/></linearGradient>
      <linearGradient id="ice" x2="0" y2="1"><stop stopColor="white"/><stop offset=".7" stopColor="#a1e0ff"/><stop offset="1" stopColor="#408aff"/></linearGradient>
      <radialGradient id="pool"><stop stopColor="#fff"/><stop offset=".55" stopColor="#8fffff"/><stop offset="1" stopColor="#216fff"/></radialGradient>
      <g id="layer" stroke="#e5ffff" strokeLinejoin="round">
        <path fill="url(#rim)" d="M-88 0v10l88 43 88-43V0Z"/>
        <path fill="url(#ice)" d="M0-43 88 0 0 43-88 0Z"/>
        <path fill="url(#pool)" d="M0-37 76 0 0 37-76 0Z"/>
        <path fill="none" strokeWidth="2" d="M-74 11l20 10m3 1.5 4 2m105-5 4-2m3-1.5 4-2m3-1.5 4-2"/>
      </g>
      <g id="node" stroke="white" strokeLinejoin="round">
        <path fill="url(#face)" d="M-48-24 0 0V55L-48 31Z"/>
        <path fill="url(#rim)" d="M0 0 48-24V31L0 55Z"/>
        <path fill="url(#ice)" d="M0-48 48-24 0 0-48-24Z"/>
        <path fill="url(#face)" d="M0-42 36-24 0-6-36-24Z"/>
      </g>
    </defs>
    <g transform="translate(160 136)">
      <use href="#layer"/><use href="#layer" y="-15"/><use href="#layer" transform="translate(0 -30) scale(.78)"/>
      <use href="#node" y="-104"/>
      <g transform="translate(-24 -89) skewY(26.56)" fill="none" stroke="white" strokeWidth="4" strokeLinejoin="round"><path d="M-4-10l-10 10 10 10M5-10 15 0 5 10"/></g>
      <path d="M10 39l9-24h3l9 24M13 31h15m10-16v24" stroke="#e0ffff" strokeWidth="3.5" fill="none" transform="translate(0 -104) skewY(-26.56)"/>
      {[-1,1].map(d => <g key={d} transform={`scale(${d} 1)`}>
        <path d="M88 4l33-17v-28M57 39l56-28h27" stroke="#69b6ff" strokeWidth="1.5" fill="none"/>
        <circle cx="140" cy="11" r="3" fill="#2789ff"/>
        <use href="#node" transform="translate(121 -47) scale(.21)"/><use href="#node" transform="translate(78 -81) scale(.12)"/>
      </g>)}
    </g>
  </svg>
}
