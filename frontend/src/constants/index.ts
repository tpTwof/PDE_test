export const roles = {
  employee: "普通员工",
  hr: "人事专员",
  finance: "财务专员",
};
export const departments = { hr: "人力资源部", finance: "财务部" };
export const states = {
  active: "已发布",
  pending: "待发布",
  withdrawn: "已撤回",
};
export const statuses = {
  answered: "已核实",
  clarify: "请选择版本",
  no_evidence: "未找到依据",
  unsupported: "超出查询范围",
  evidence_only: "原文摘录",
};
export const modes = {
  none: "未检索",
  keyword: "仅关键词检索",
  hybrid: "混合检索",
};
export const reasons = {
  embedding_disabled: "语义检索未开启",
  index_unavailable: "向量索引暂不可用",
  embedding_timeout: "语义检索超时",
  generation_disabled: "生成服务未开启",
  generation_timeout: "生成服务超时",
};
