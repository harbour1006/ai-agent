const alternate = process.env.PORTAL_ALT_PORTS === '1'
export const webPort = alternate ? 15174 : 15173
export const backend = `http://127.0.0.1:${alternate ? 18089 : 18088}`
