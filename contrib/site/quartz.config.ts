import { loadQuartzConfig, loadQuartzLayout } from "./quartz/plugins/loader/config-loader"
import { layoutOverrides } from "./quartz.layout"

const baseUrl = process.env.SITE_BASE_URL?.trim()
if (!baseUrl) {
  throw new Error("SITE_BASE_URL is required")
}

const config = await loadQuartzConfig({ baseUrl })

export default config
export const layout = await loadQuartzLayout(layoutOverrides)
