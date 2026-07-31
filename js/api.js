// 数据访问层: 封装对 data/ 下各 JSON 文件的读取。
window.GK = window.GK || {};

GK.api = {
  _index: null,

  async loadIndex() {
    if (this._index) return this._index;
    const res = await fetch(`${GK.DATA_DIR}/index.json`);
    if (!res.ok) throw new Error(`加载 index.json 失败 (${res.status})`);
    this._index = await res.json();
    return this._index;
  },

  // 按省查校: data/by_province/<省slug>/<年>_<科类slug>_<层次slug>.json
  // batchSlug 默认 "benke"(本科)。若该组合不存在返回 null。
  async loadProvince(provCode, year, categorySlug, batchSlug = "benke") {
    const res = await fetch(
      `${GK.DATA_DIR}/by_province/${provCode}/${year}_${categorySlug}_${batchSlug}.json`
    );
    if (!res.ok) return null;
    return res.json();
  },

  // 全部学校清单(搜索联想)
  async loadSchoolsIndex() {
    const res = await fetch(`${GK.DATA_DIR}/schools_index.json`);
    if (!res.ok) return [];
    return res.json();
  },

  // 按校查分: data/by_school/<学校代码>.json
  async loadSchool(code) {
    const res = await fetch(`${GK.DATA_DIR}/by_school/${code}.json`);
    if (!res.ok) return null;
    return res.json();
  },
};
