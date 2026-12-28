// 分类只影响本机展示，未识别的新目录保留在「其他」里。
export const groups = {
  code: ['开发与编程', 'code-xml', 'blue'],
  design: ['前端与设计', 'palette', 'violet'],
  quality: ['测试与质量', 'scan-search', 'amber'],
  delivery: ['项目与交付', 'git-branch', 'green'],
  ops: ['运维与部署', 'server', 'cyan'],
  data: ['数据与配置', 'database', 'rose'],
  tools: ['工具与服务', 'blocks', 'slate'],
  other: ['其他', 'folder', 'slate']
};

// 目录预设只补足缺失的字段，不覆盖用户填写的名称和说明。
const items = [
  ['project-review','quality','scan-search','blue'],
  ['implement-and-commit','code','square-terminal','violet'],
  ['pr-merge','delivery','git-merge','green'],
  ['frontend-design','design','palette','rose','前端设计','设计有辨识度的页面和组件，打磨布局、排版与交互细节'],
  ['docker-management','ops','container','cyan'],
  ['data-reconciliation','data','database','amber'],
  ['project-acceptance','quality','clipboard-check','green'],
  ['pr-to-release','delivery','rocket','orange'],
  ['remote-branch-sync','delivery','git-pull-request','blue'],
  ['local-port-management','ops','cable','violet'],
  ['resource-registration','ops','boxes','cyan'],
  ['project-ledger','delivery','notebook-tabs','amber'],
  ['project-initialization','delivery','folder-plus','green'],
  ['release-artifact-check','delivery','package-check','blue'],
  ['production-deployment','ops','cloud-upload','green'],
  ['skill-release-check','quality','list-checks','violet'],
  ['api-contract-check','quality','braces','cyan'],
  ['async-job-reliability','quality','timer-reset','amber'],
  ['bug-reproduction','quality','bug','rose'],
  ['frontend-acceptance','quality','monitor-check','violet'],
  ['log-diagnosis','quality','file-search','blue'],
  ['database-migration-check','data','database-zap','violet'],
  ['backup-restore-verification','data','archive-restore','green'],
  ['configuration-management','data','settings-2','blue'],
  ['upgrade-rollback-test','quality','history','cyan'],
  ['chinese-code-comments','code','message-square-code','orange'],
  ['dependency-upgrade','code','package-open','amber'],
  ['django-best-practices','code','code-xml','green'],
  ['vue-vben-admin','design','panels-top-left','green'],
  ['apple-design','design','apple','slate','Apple 界面设计','为 Apple 平台设计界面，核对布局、交互和平台惯例'],
  ['ui-ux-pro-max','design','pen-tool','violet','UI/UX 设计助手','为产品界面选择配色、字体、组件和交互方案'],
  ['vue-best-practices','design','triangle','green','Vue 最佳实践','按 Vue 的推荐模式编写和优化组件与响应式逻辑'],
  ['vue-testing-best-practices','quality','flask-conical','green','Vue 测试','验证 Vue 组件行为、用户交互和页面状态'],
  ['vercel-react-best-practices','design','atom','blue','React 性能优化','按 Vercel 实践优化 React 和 Next.js 页面性能'],
  ['accelint-ts-best-practices','code','file-code-2','blue','TypeScript 最佳实践','编写和审查 TypeScript，改善类型安全与可维护性'],
  ['python-code-style','code','code-xml','amber','Python 代码风格','统一 Python 命名、格式、注释和类型标注'],
  ['python-patterns','code','puzzle','blue','Python 开发模式','使用惯用的 Python 结构组织和实现功能'],
  ['python-anti-patterns','code','shield-alert','rose','Python 反模式检查','识别 Python 代码中的常见反模式和维护风险'],
  ['django-patterns','code','layout-template','green','Django 开发模式','设计 Django 模型、视图、数据访问与服务结构'],
  ['fastapi','code','zap','green','FastAPI 开发','构建和维护 FastAPI 应用、依赖和接口'],
];
// 额外安装的技能根据标识分类，项目名称和调用内容从当前目录读取。
const patterns = [
  [/release|workflow|deploy-pipeline/,'delivery','rocket','violet'],
  [/login|account|bot|faucet|switch/,'tools','key-round','green'],
  [/dns|domain|network/,'ops','globe','cyan'],
  [/server|cloud|proxy|connect|deploy/,'ops','server','blue'],
  [/database|sql|data|config/,'data','database','rose'],
  [/review|check|test/,'quality','list-checks','amber'],
  [/design|frontend|layout/,'design','palette','violet'],
  [/python|typescript|code/,'code','code-xml','blue']
];
const byId = new Map(items.map(([id,group,icon,color,title,summary],order) =>
  [id, {group,icon,color,title,summary,order}]));
export function decorate(skill) {
  const [,group,icon,color] = patterns.find(([pattern]) => pattern.test(skill.id)) || [null,'other','blocks','green'];
  const item = byId.get(skill.id) || {group,icon,color,order:items.length};
  return {...item, ...skill, title:skill.title || item.title || skill.id,
    summary:skill.summary || skill.description || item.summary || ''};
}
