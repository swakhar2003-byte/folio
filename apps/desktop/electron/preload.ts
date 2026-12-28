import { contextBridge, ipcRenderer } from 'electron'

contextBridge.exposeInMainWorld('desktop', {
  platform: process.platform,
  saveFile: (name: string, data: ArrayBuffer): Promise<string | null> =>
    ipcRenderer.invoke('save-file', name, data)
})
