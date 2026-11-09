Page({
  onShow() {
    const app = getApp()
    if (app.isGuest()) {
      wx.switchTab({ url: "/pages/chat/chat" })
    }
  },

  enterGuest() {
    getApp().enterGuest()
    wx.switchTab({ url: "/pages/chat/chat" })
  },
})
