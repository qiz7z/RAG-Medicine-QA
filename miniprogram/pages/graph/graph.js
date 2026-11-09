const api = require("../../utils/api")

const REL_CN = {
  treats: "主治",
  treated_by: "可由",
  ingredient: "组成",
  in_formula: "入方",
  contraindication: "配伍禁忌",
  flavor: "性味",
  meridian: "归经",
  effect: "功效",
  attention: "注意",
  process: "炮制",
  source: "来源",
  usage: "用法",
}

function relName(edgeOrNode) {
  return (
    (edgeOrNode && edgeOrNode.label) ||
    REL_CN[edgeOrNode && edgeOrNode.relation] ||
    (edgeOrNode && edgeOrNode.relation) ||
    ""
  )
}

function layoutGraph(center, nodes, edges) {
  const others = (nodes || []).filter((n) => n.relation !== "center")
  const n = others.length
  const pos = {}
  pos[`${center.kind}:${center.name}`] = { x: 50, y: 50 }
  const radius = n > 8 ? 40 : 36
  const satellites = others.map((node, i) => {
    const angle = (2 * Math.PI * i) / n - Math.PI / 2
    const left = 50 + radius * Math.cos(angle)
    const top = 50 + radius * Math.sin(angle)
    pos[node.id] = { x: left, y: top }
    return { ...node, left, top }
  })
  const raw = (edges && edges.length
    ? edges
    : others.map((node) => ({
        source: `${center.kind}:${center.name}`,
        target: node.id,
        relation: node.relation,
        label: relName(node),
      })))
  const seen = {}
  const lines = []
  raw.forEach((edge) => {
    const a = pos[edge.source]
    const b = pos[edge.target]
    if (!a || !b) return
    const key = [edge.source, edge.target].sort().join("|")
    if (seen[key]) return
    seen[key] = true
    const dx = b.x - a.x
    const dy = b.y - a.y
    const len = Math.sqrt(dx * dx + dy * dy)
    const deg = (Math.atan2(dy, dx) * 180) / Math.PI
    const name = relName(edge)
    const label = name === "center" ? "" : name
    lines.push({
      id: key,
      left: a.x,
      top: a.y,
      length: len,
      deg,
      midLeft: a.x + dx * 0.55,
      midTop: a.y + dy * 0.55,
      label,
      showLabel: !!label,
    })
  })
  return { satellites, lines }
}

function applySelection(center, nodes, selectedId) {
  const selected = (nodes || []).find((n) => n.id === selectedId) || nodes[0]
  const isCenter = !selected || selected.relation === "center"
  const kind = isCenter ? center.kind : selected.kind
  return {
    selectedId: selected ? selected.id : "",
    selectedLabel: isCenter ? center.name : selected.label,
    selectedHint: isCenter
      ? (kind === "disease" ? "当前病证" : kind === "graph" ? "全库总览" : "当前药品")
      : selected.hint || "",
    selectedPreview: isCenter
      ? center.overview || "点周围节点查看治疗关系。"
      : selected.hint || "",
    canEnter: !isCenter,
    centerId: `${center.kind}:${center.name}`,
  }
}

Page({
  data: {
    keyword: "",
    loading: false,
    error: "",
    center: null,
    nodes: [],
    satellites: [],
    lines: [],
    selectedId: "",
    selectedLabel: "",
    selectedHint: "",
    selectedPreview: "",
    canEnter: false,
    centerId: "",
  },

  onLoad(options) {
    if (!getApp().requireGuest()) return
    const drug = decodeURIComponent(options.drug || options.q || "")
    this.setData({ keyword: drug })
    this.loadGraph(drug)
  },

  onShow() {
    if (!getApp().requireGuest()) return
  },

  onInput(e) {
    this.setData({ keyword: e.detail.value })
  },

  onSearch() {
    this.loadGraph((this.data.keyword || "").trim())
  },

  loadGraph(q) {
    this.setData({ loading: true, error: "", center: null })
    api
      .drugGraph(q)
      .then((res) => {
        const center = res.center
        const nodes = res.nodes || []
        const selected = applySelection(center, nodes, `${center.kind}:${center.name}`)
        const laid = layoutGraph(center, nodes, res.edges || [])
        this.setData({
          loading: false,
          error: "",
          center,
          nodes,
          satellites: laid.satellites,
          lines: laid.lines,
          keyword: center.kind === "graph" ? "" : center.name,
          ...selected,
        })
      })
      .catch((err) => {
        this.setData({
          loading: false,
          center: null,
          error: err.message || "未找到该药品或病证",
        })
      })
  },

  onTapNode(e) {
    const id = e.currentTarget.dataset.id
    if (!id || id === this.data.centerId) {
      const patch = applySelection(this.data.center, this.data.nodes, id)
      this.setData(patch)
      return
    }
    const node = (this.data.nodes || []).find((n) => n.id === id)
    if (!node) return
    this.setData({ keyword: node.label })
    this.loadGraph(node.label)
  },

  onTapSection(e) {
    const name = e.currentTarget.dataset.name
    const node = this.data.nodes.find((n) => n.label === name)
    if (node) {
      this.setData(applySelection(this.data.center, this.data.nodes, node.id))
      return
    }
    this.loadGraph(name)
  },

  enterSelected() {
    const node = this.data.nodes.find((n) => n.id === this.data.selectedId)
    if (!node || node.relation === "center") return
    this.setData({ keyword: node.label })
    this.loadGraph(node.label)
  },

  askDrug() {
    const name = this.data.selectedLabel || (this.data.center && this.data.center.name)
    if (!name) return
    const kind = (this.data.center && this.data.center.kind) || "drug"
    const selected = this.data.nodes.find((n) => n.id === this.data.selectedId)
    const askKind = selected && selected.relation !== "center" ? selected.kind : kind
    if (askKind === "graph") return
    const q =
      askKind === "disease"
        ? `药典里哪些药用于${name}？`
        : `${name}的功能与主治是什么？`
    wx.setStorageSync("pendingQuestion", q)
    wx.switchTab({ url: "/pages/chat/chat" })
  },
})
