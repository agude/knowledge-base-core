import { loadQuartzConfig, loadQuartzLayout } from "./quartz/plugins/loader/config-loader"
import { layoutOverrides } from "./quartz.layout"

const config = await loadQuartzConfig({
  pageTitle: "Knowledge Base",
  pageTitleSuffix: "",
  enableSPA: true,
  enablePopovers: true,
  analytics: null,
  locale: "en-US",
  baseUrl: process.env.SITE_BASE_URL?.trim() || undefined,
  ignorePatterns: ["observations/**", "questions/**", "cache/**", "AGENTS.md", "plan.md"],
  links: { markdownLinkResolution: "relative" },
  publishAssets: "referenced",
})

export default config
export const layout = await loadQuartzLayout(layoutOverrides)
