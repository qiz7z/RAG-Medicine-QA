App({
  globalData: {
    userId: "",
    health: null,
  },

  onLaunch() {
    const userId = wx.getStorageSync("userId")
    const guestSession = wx.getStorageSync("guestSession")
    if (userId && guestSession) {
      this.globalData.userId = userId
    } else if (userId && !guestSession) {
      // 旧版启动即写 userId，视为已经进入的游客
      wx.setStorageSync("guestSession", true)
      this.globalData.userId = userId
    }
    this.refreshHealth()
  },

  isGuest() {
    return !!(wx.getStorageSync("guestSession") && this.globalData.userId)
  },

  enterGuest() {
    let userId = wx.getStorageSync("userId")
    if (!userId) {
      userId = "guest_" + Math.random().toString(16).slice(2, 10)
      wx.setStorageSync("userId", userId)
    }
    wx.setStorageSync("guestSession", true)
    this.globalData.userId = userId
  },

  exitGuest() {
    wx.removeStorageSync("userId")
    wx.removeStorageSync("guestSession")
    wx.removeStorageSync("pendingQuestion")
    this.globalData.userId = ""
  },

  requireGuest() {
    if (this.isGuest()) return true
    wx.reLaunch({ url: "/pages/login/login" })
    return false
  },

  refreshHealth() {
    const api = require("./utils/api")
    return api
      .health()
      .then((data) => {
        this.globalData.health = data
        return data
      })
      .catch(() => {
        this.globalData.health = null
        return null
      })
  },
})
