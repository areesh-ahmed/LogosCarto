export type DisplayMode = 'cloud' | 'mesh' | 'both'
export type ColorMode = 'rgb' | 'conf' | 'height'

export interface ViewState {
  display: DisplayMode
  colorMode: ColorMode
  pointSize: number
  showTrajectory: boolean
}

export type CameraViewPreset = 'fit' | 'reset' | 'top' | 'front' | 'side'

export const DEFAULT_VIEW_STATE: ViewState = {
  display: 'mesh',
  colorMode: 'rgb',
  pointSize: 1.5,
  showTrajectory: false,
}
