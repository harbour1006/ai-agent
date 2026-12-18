import styles from './App.module.css'

export const name = import.meta.env.VITE_APP_NAME?.trim() || '河北OPC Token平台'

function Mark() {
  return <g fill="currentColor">
    <path d="M20 0 38 10 30 14.5 20 9 10 14.5 2 10Z"/>
    <path d="M2 13.5 10 18v11l10 5.6V43L2 33Z"/>
    <path d="M38 13.5 30 18v11l-7 4V41l15-8Z"/>
    <path d="m13 19 7-4 7 4v8l-7 4-7-4Z" fill="#73e6ff"/>
  </g>
}

export function Brand() {
  return <div className={styles.brand}>
    <svg width="34" height="37" viewBox="0 0 40 44" aria-hidden><Mark /></svg>{name}
  </div>
}

// A layered processor and its glass core, drawn on a 2:1 isometric grid.
export function Core() {
  return <svg className={styles.core} viewBox="0 0 720 470" aria-hidden>
    <defs>
      <linearGradient id="edge"><stop stopColor="#387dff"/><stop offset=".49" stopColor="#112eaa"/><stop offset=".5" stopColor="#6ab5ff"/><stop offset="1" stopColor="#2452e1"/></linearGradient>
      <linearGradient id="plane" x2=".2" y2="1"><stop stopColor="#193891"/><stop offset=".7" stopColor="#1277fa"/><stop offset="1" stopColor="#7aeaff"/></linearGradient>
      <linearGradient id="glass" x2=".45" y2="1"><stop stopColor="#bffaff" stopOpacity=".95"/><stop offset=".45" stopColor="#42baff" stopOpacity=".36"/><stop offset="1" stopColor="#407cff" stopOpacity=".84"/></linearGradient>
      <radialGradient id="halo"><stop stopColor="white"/><stop offset=".26" stopColor="#42f4ff" stopOpacity=".8"/><stop offset="1" stopColor="#0085ff" stopOpacity="0"/></radialGradient>
      <filter id="light" x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="5"/></filter>
      <pattern id="dots" width="36" height="18" patternUnits="userSpaceOnUse"><path d="M0 9h1M18 0h1" stroke="#9cf7ff" strokeWidth="2"/></pattern>
      <g id="circuit" stroke="#71dfff" fill="none">
        {Array.from({length: 8}, (_, i) => <path key={i} opacity={0.25+i%3*.18} d={`M0 ${i*13} l200 100 42 -21 100 50`} />)}
        <path d="M54 53 200 126 242 105 290 129M70 126 200 191 242 170 275 186" strokeWidth="2"/>
        <circle cx="54" cy="53" r="4" fill="white"/><circle cx="70" cy="126" r="3" fill="#65efff"/>
      </g>
      <g id="chip" stroke="#8ae5ff" strokeLinejoin="round">
        <path d="M-170 0v18l170 85 170-85V0" fill="url(#edge)"/>
        <path d="M0-85 170 0 0 85-170 0Z" fill="url(#plane)"/>
        <path d="M0-77 154 0 0 77-154 0Z" fill="#143dbd" opacity=".65"/>
        {[-1,1].map(side => <g key={side} transform={`scale(${side} 1)`}>
          {Array.from({length:12},(_,i) => <path key={i} d={`M${32+i*9} ${74-i*4.5}v8`} strokeWidth="3" opacity={i%4 ? .5 : 1}/>)}
        </g>)}
      </g>
    </defs>
    <path d="M0 95H720V470H0Z" fill="url(#dots)" opacity=".32"/>
    {[-1,1].map(side => <g key={side} transform={`translate(${side===1 ? 0 : 720} 0) scale(${side} 1)`}>
      <use href="#circuit" y="60"/><use href="#circuit" transform="translate(0 445) scale(1 -1)"/>
    </g>)}
    <g transform="translate(360 255)">
      <ellipse rx="280" ry="143" fill="url(#halo)"/>
      <g fill="none" stroke="#69deff"><ellipse rx="275" ry="130" strokeDasharray="3 9"/><ellipse rx="245" ry="114" opacity=".5"/></g>
      <use href="#chip" y="18"/><use href="#chip" y="-8"/><use href="#chip" transform="translate(0 -30) scale(.78)"/>
      <ellipse cy="-30" rx="165" ry="76" fill="url(#halo)"/>
      {[-122,-107,127,151,183,-177].map((x,i) => <g key={x} transform={`translate(${x} ${-85-i%3*30})`}>
        <path d="M0 0v85" stroke="#6beaff" opacity=".5"/><circle r="7" fill="#72ffff" filter="url(#light)"/><circle r="2.5" fill="white"/>
      </g>)}
      <g stroke="#c7ffff" strokeWidth="1.6" strokeLinejoin="round">
        <path d="M-88-160 0-204 88-160 0-116Z" fill="url(#glass)"/>
        <path d="M-88-160 0-116V-16L-88-60Z" fill="url(#glass)"/>
        <path d="M88-160 0-116V-16L88-60Z" fill="url(#plane)" opacity=".88"/>
        <path d="M-88-60 0-104 88-60M0-104V-204" fill="none" opacity=".38" strokeDasharray="4 5"/>
        <path d="M-88-160 0-116 88-160M0-116V-16" fill="none" filter="url(#light)" strokeWidth="8"/>
      </g>
      <g transform="translate(-70 -135) skewY(26.565) scale(1.3)" color="white"><Mark/></g>
      <path d="M-291 15C-313 149 198 15 273-116C303-169 188-162 95-138" fill="none" stroke="#adfaff" strokeWidth="1.5"/>
      <circle cx="184" cy="-35" r="16" fill="url(#halo)"/><circle cx="184" cy="-35" r="4" fill="white"/>
    </g>
  </svg>
}
