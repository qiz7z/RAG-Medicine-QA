const api = require("../../utils/api")

Page({
  data: {
    query: "",
    results: [],
    loading: false,
    searched: false,
    latencyMs: 0,
  },

  onShow() {
    if (!getApp().requireGuest()) return
  },

  onInput(e) {
    this.setData({ query: e.detail.value })
  },

  onSearch() {
    const q = (this.data.query || "").trim()
    if (!q || this.data.loading) return
    this.setData({ loading: true, searched: true })
    api
      .search({ q, topK: 8 })
      .then((res) => {
        const results = (res.results || []).map((item) => ({
          ...item,
          score: Number(item.score || 0).toFixed(3),
        }))
        this.setData({
          results,
          latencyMs: res.latency_ms || 0,
          loading: false,
        })
      })
      .catch((err) => {
        this.setData({ results: [], loading: false })
        wx.showToast({ title: err.message || "检索失败", icon: "none" })
      })
  },

  openGraph(e) {
    const name = e.currentTarget.dataset.name
    if (!name) return
    wx.navigateTo({
      url: `/pages/graph/graph?drug=${encodeURIComponent(name)}`,
    })
  },
})
