const api = require("../../utils/api")

Page({
  data: {
    facts: [],
    loading: false,
    guestId: "",
  },

  onShow() {
    const app = getApp()
    if (!app.requireGuest()) return
    this.setData({ guestId: app.globalData.userId || "" })
    this.loadFacts()
  },

  onExitGuest() {
    wx.showModal({
      title: "退出游客？",
      content: "本机这份身份会清掉。用药档案还在服务器上，换新游客看不到。",
      success: (res) => {
        if (!res.confirm) return
        getApp().exitGuest()
        wx.reLaunch({ url: "/pages/login/login" })
      },
    })
  },

  loadFacts() {
    this.setData({ loading: true })
    api
      .listFacts()
      .then((res) => {
        this.setData({ facts: res.facts || [], loading: false })
      })
      .catch(() => {
        this.setData({ facts: [], loading: false })
        wx.showToast({ title: "档案加载失败", icon: "none" })
      })
  },

  onDelete(e) {
    const id = e.currentTarget.dataset.id
    wx.showModal({
      title: "删除这条记录？",
      content: "删除后回答将不再参考它。",
      success: (res) => {
        if (!res.confirm) return
        api
          .deleteFact(id)
          .then(() => this.loadFacts())
          .catch(() => wx.showToast({ title: "删除失败", icon: "none" }))
      },
    })
  },
})
