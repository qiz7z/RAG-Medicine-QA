const api = require("../../utils/api")

Page({
  data: {
    keyword: "",
    drugs: [],
    loading: false,
    totalText: "点击查询浏览药典收录药品",
  },

  onShow() {
    if (!getApp().requireGuest()) return
    if (!this.data.drugs.length && !this.data.loading) {
      this.onSearch()
    }
  },

  onInput(e) {
    this.setData({ keyword: e.detail.value })
  },

  onSearch() {
    if (this.data.loading) return
    this.setData({ loading: true })
    api
      .listDrugs({ keyword: (this.data.keyword || "").trim(), limit: 120 })
      .then((res) => {
        const drugs = res.drugs || []
        this.setData({
          drugs,
          loading: false,
          totalText: drugs.length
            ? `显示 ${drugs.length} 种药品，点名称查看知识图谱`
            : "未找到匹配药品",
        })
      })
      .catch((err) => {
        this.setData({ loading: false, drugs: [] })
        wx.showToast({ title: err.message || "加载失败", icon: "none" })
      })
  },

  askDrug(e) {
    const name = e.currentTarget.dataset.name
    if (!name) return
    wx.navigateTo({
      url: `/pages/graph/graph?drug=${encodeURIComponent(name)}`,
    })
  },
})
