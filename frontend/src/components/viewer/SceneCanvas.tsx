import { OrbitControls } from '@react-three/drei'
import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { memo, Suspense, useEffect, useMemo, useRef } from 'react'
import * as THREE from 'three'
import type { OrbitControls as OrbitControlsImpl } from 'three-stdlib'
import type { ViewerMeta } from '../../api/types'
import type { MeasureTool, Measurement, Vec3 } from '../../lib/measure'
import { ErrorBoundary } from './ErrorBoundary'
import { MeasureLayer } from './MeasureLayer'
import { MeshModel } from './MeshModel'
import { PointCloud } from './PointCloud'
import { Trajectory } from './Trajectory'
import type { CameraViewPreset, ViewState } from './types'

export interface SceneInfo {
  mppx: number
  northRad: number
}

interface Props {
  meta: ViewerMeta
  cloudUrl: string
  meshUrl: string
  view: ViewState
  active: boolean
  measureTool: MeasureTool | null
  cameraPreset?: { type: CameraViewPreset; timestamp: number } | null
  onPick: (p: Vec3) => void
  onHover: (p: Vec3 | null) => void
  hover: Vec3 | null
  draft: { tool: MeasureTool; points: Vec3[] } | null
  measurements: Measurement[]
  onSceneInfo: (info: SceneInfo) => void
  onReady: () => void
  onHasConfidence?: (has: boolean) => void
  onAssetError?: (kind: 'cloud' | 'mesh', message: string) => void
}

function bboxMetrics(meta: ViewerMeta) {
  const { min, max } = meta.bbox_enu
  const center = new THREE.Vector3(
    (min[0] + max[0]) / 2,
    (min[1] + max[1]) / 2,
    (min[2] + max[2]) / 2,
  )
  const diag = new THREE.Vector3(
    max[0] - min[0],
    max[1] - min[1],
    max[2] - min[2],
  ).length()
  return { center, diag }
}

function RaycasterConfig({ threshold }: { threshold: number }) {
  const raycaster = useThree((s) => s.raycaster)
  useEffect(() => {
    // shared scene raycaster — mutating params is the documented r3f approach
    // oxlint-disable-next-line react/immutability
    raycaster.params.Points = { threshold }
  }, [raycaster, threshold])
  return null
}

function CameraController({
  preset,
  center,
  diag,
}: {
  preset: { type: CameraViewPreset; timestamp: number } | null | undefined
  center: THREE.Vector3
  diag: number
}) {
  const { camera } = useThree()
  const controls = useThree((s) => s.controls) as unknown as OrbitControlsImpl | null

  useEffect(() => {
    if (!preset || !controls) return

    const dist = Math.max(1.0, diag * 1.5)
    switch (preset.type) {
      case 'fit':
      case 'reset': {
        const dir = new THREE.Vector3(0.55, -0.95, 0.7).normalize()
        camera.position.copy(center.clone().add(dir.multiplyScalar(dist)))
        camera.up.set(0, 0, 1)
        controls.target.copy(center)
        break
      }
      case 'top': {
        camera.position.set(center.x, center.y, center.z + dist * 1.2)
        camera.up.set(0, 1, 0) // North is +Y
        controls.target.copy(center)
        break
      }
      case 'front': {
        camera.position.set(center.x, center.y - dist * 1.2, center.z)
        camera.up.set(0, 0, 1)
        controls.target.copy(center)
        break
      }
      case 'side': {
        camera.position.set(center.x + dist * 1.2, center.y, center.z)
        camera.up.set(0, 0, 1)
        controls.target.copy(center)
        break
      }
    }
    camera.updateProjectionMatrix()
    controls.update()
  }, [preset, center, diag, camera, controls])

  return null
}

function SceneInfoReporter({ onSceneInfo }: { onSceneInfo: (i: SceneInfo) => void }) {
  const last = useRef(0)
  const prev = useRef<SceneInfo>({ mppx: 0, northRad: 0 })
  const right = useMemo(() => new THREE.Vector3(), [])
  const up = useMemo(() => new THREE.Vector3(), [])
  const north = useMemo(() => new THREE.Vector3(0, 1, 0), [])

  useFrame((state) => {
    const now = state.clock.elapsedTime
    if (now - last.current < 0.25) return
    last.current = now

    const cam = state.camera as THREE.PerspectiveCamera
    const controls = state.controls as unknown as { target?: THREE.Vector3 } | null
    const target = controls?.target ?? new THREE.Vector3()
    const dist = cam.position.distanceTo(target)
    const vfov = (cam.fov * Math.PI) / 180
    const mppx = (2 * Math.tan(vfov / 2) * dist) / state.size.height

    // Project world North (+Y) onto the camera's screen-right / screen-up basis
    // so the compass never flips 180 deg when the world origin is behind the camera.
    right.set(1, 0, 0).applyQuaternion(cam.quaternion)
    up.set(0, 1, 0).applyQuaternion(cam.quaternion)
    const northRad = Math.atan2(north.dot(right), north.dot(up))

    if (
      Math.abs(mppx - prev.current.mppx) > mppx * 0.05 ||
      Math.abs(northRad - prev.current.northRad) > 0.05
    ) {
      prev.current = { mppx, northRad }
      onSceneInfo({ mppx, northRad })
    }
  })
  return null
}

function SceneCanvasComponent({
  meta,
  cloudUrl,
  meshUrl,
  view,
  active,
  measureTool,
  cameraPreset,
  onPick,
  onHover,
  hover,
  draft,
  measurements,
  onSceneInfo,
  onReady,
  onHasConfidence,
  onAssetError,
}: Props) {
  const { center, diag } = useMemo(() => bboxMetrics(meta), [meta])

  const camPos = useMemo(() => {
    const dir = new THREE.Vector3(0.55, -0.95, 0.7).normalize()
    return center.clone().add(dir.multiplyScalar(diag * 1.25))
  }, [center, diag])

  // Stable initial OrbitControls target to prevent snapping on re-render
  const initialTarget = useMemo(
    () => new THREE.Vector3(center.x, center.y, center.z),
    [center.x, center.y, center.z],
  )

  const markerRadius = Math.max(0.005, diag * 0.004)
  const pointThreshold = Math.min(
    Math.max(0.005, diag * 0.02),
    Math.max(0.005, 2 * (meta.median_spacing_m || 0.02)),
  )

  const meshVisible = view.display !== 'cloud'
  const cloudVisible = view.display !== 'mesh'
  const measuring = measureTool != null
  const meshPickable = measuring && meshVisible
  const cloudPickable = measuring && cloudVisible && !meshVisible

  return (
    <Canvas
      dpr={[1, 2]}
      frameloop={active ? 'always' : 'demand'}
      gl={{ antialias: true, powerPreference: 'high-performance' }}
      camera={{
        position: [camPos.x, camPos.y, camPos.z],
        up: [0, 0, 1],
        fov: 50,
        near: Math.max(0.001, diag / 5000),
        far: Math.max(500, diag * 50),
      }}
      onCreated={(state) => {
        state.gl.setClearColor('#121212')
        state.camera.up.set(0, 0, 1)
      }}
    >
      <ambientLight intensity={0.55} />
      <hemisphereLight args={[0xffffff, 0x384049, 1.35]} />
      <directionalLight position={[diag, -diag, diag * 1.5]} intensity={1.4} />

      <RaycasterConfig threshold={pointThreshold} />
      <SceneInfoReporter onSceneInfo={onSceneInfo} />
      <CameraController preset={cameraPreset} center={center} diag={diag} />
      <OrbitControls
        makeDefault
        target={initialTarget}
        enableDamping={true}
        dampingFactor={0.05}
        minDistance={Math.max(0.01, diag * 0.02)}
        maxDistance={Math.max(100, diag * 25)}
        mouseButtons={{
          LEFT: THREE.MOUSE.ROTATE,
          MIDDLE: THREE.MOUSE.DOLLY,
          RIGHT: THREE.MOUSE.PAN,
        }}
      />

      <ErrorBoundary onError={(msg) => onAssetError?.('cloud', msg)}>
        <Suspense fallback={null}>
          <PointCloud
            url={cloudUrl}
            colorMode={view.colorMode}
            size={view.pointSize}
            visible={cloudVisible}
            pickable={cloudPickable}
            onPick={onPick}
            onHover={onHover}
            onReady={onReady}
            onHasConfidence={onHasConfidence}
          />
        </Suspense>
      </ErrorBoundary>
      <ErrorBoundary onError={(msg) => onAssetError?.('mesh', msg)}>
        <Suspense fallback={null}>
          <MeshModel
            url={meshUrl}
            colorMode={view.colorMode}
            visible={meshVisible}
            pickable={meshPickable}
            onPick={onPick}
            onHover={onHover}
            onReady={onReady}
          />
        </Suspense>
      </ErrorBoundary>

      <Trajectory
        points={meta.trajectory_enu}
        visible={view.showTrajectory}
        dotRadius={markerRadius * 1.3}
      />

      <MeasureLayer
        measurements={measurements}
        draft={draft}
        hover={measuring ? hover : null}
        markerRadius={markerRadius}
      />
    </Canvas>
  )
}

export const SceneCanvas = memo(SceneCanvasComponent, (prev, next) => {
  return (
    prev.meta === next.meta &&
    prev.cloudUrl === next.cloudUrl &&
    prev.meshUrl === next.meshUrl &&
    prev.active === next.active &&
    prev.measureTool === next.measureTool &&
    prev.hover === next.hover &&
    prev.draft === next.draft &&
    prev.measurements === next.measurements &&
    prev.cameraPreset === next.cameraPreset &&
    prev.onPick === next.onPick &&
    prev.onHover === next.onHover &&
    prev.onSceneInfo === next.onSceneInfo &&
    prev.onReady === next.onReady &&
    prev.onHasConfidence === next.onHasConfidence &&
    prev.onAssetError === next.onAssetError &&
    prev.view.display === next.view.display &&
    prev.view.colorMode === next.view.colorMode &&
    prev.view.pointSize === next.view.pointSize &&
    prev.view.showTrajectory === next.view.showTrajectory
  )
})
