import { useLoader } from '@react-three/fiber'
import type { ThreeEvent } from '@react-three/fiber'
import { useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import * as THREE from 'three'
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js'
import { turbo, viridis } from '../../lib/colormaps'
import type { Vec3 } from '../../lib/measure'
import type { ColorMode } from './types'

interface Props {
  url: string
  colorMode: ColorMode
  size: number
  visible: boolean
  pickable: boolean
  onPick: (p: Vec3) => void
  onHover: (p: Vec3 | null) => void
  onReady: () => void
  onHasConfidence?: (has: boolean) => void
}

export function PointCloud({
  url,
  colorMode,
  size,
  visible,
  pickable,
  onPick,
  onHover,
  onReady,
  onHasConfidence,
}: Props) {
  const geom = useLoader(PLYLoader, url, (loader) => {
    loader.setCustomPropertyNameMapping({ conf: ['conf'] })
  }) as THREE.BufferGeometry

  const ref = useRef<THREE.Points>(null)

  const palettes = useMemo(() => {
    const n = geom.attributes.position.count
    const pos = geom.attributes.position.array as Float32Array

    const rgb = new Float32Array(n * 3)
    const src = geom.attributes.color
    for (let i = 0; i < n; i++) {
      if (src) {
        rgb[i * 3] = src.getX(i)
        rgb[i * 3 + 1] = src.getY(i)
        rgb[i * 3 + 2] = src.getZ(i)
      } else {
        rgb[i * 3] = rgb[i * 3 + 1] = rgb[i * 3 + 2] = 0.8
      }
    }

    const confAttr = geom.attributes.conf as THREE.BufferAttribute | undefined
    const hasConfidence = confAttr != null
    const conf = new Float32Array(n * 3)
    for (let i = 0; i < n; i++) {
      if (confAttr) {
        let c = confAttr.getX(i)
        if (c > 1) c /= 255
        const [r, g, b] = turbo(c)
        conf[i * 3] = r
        conf[i * 3 + 1] = g
        conf[i * 3 + 2] = b
      } else {
        // No real confidence attribute present — render neutral gray instead of fabricating values.
        conf[i * 3] = conf[i * 3 + 1] = conf[i * 3 + 2] = 0.65
      }
    }

    let zmin = Infinity
    let zmax = -Infinity
    for (let i = 0; i < n; i++) {
      const z = pos[i * 3 + 2]
      if (z < zmin) zmin = z
      if (z > zmax) zmax = z
    }
    const span = zmax - zmin || 1
    const height = new Float32Array(n * 3)
    for (let i = 0; i < n; i++) {
      const [r, g, b] = viridis((pos[i * 3 + 2] - zmin) / span)
      height[i * 3] = r
      height[i * 3 + 1] = g
      height[i * 3 + 2] = b
    }

    return { rgb, conf, height, hasConfidence }
  }, [geom])

  useEffect(() => {
    onHasConfidence?.(palettes.hasConfidence)
  }, [onHasConfidence, palettes.hasConfidence])

  useLayoutEffect(() => {
    const arr =
      colorMode === 'rgb'
        ? palettes.rgb
        : colorMode === 'conf'
          ? palettes.conf
          : palettes.height
    // fresh BufferAttribute each time → three re-uploads without a needsUpdate flag
    geom.setAttribute('color', new THREE.BufferAttribute(arr, 3))
  }, [geom, palettes, colorMode])

  // Lightweight viewer-side LOD optimization for large point clouds (>350k points)
  // In view mode, uses a strided index to reduce GPU vertex processing by 50%.
  // In measure mode (pickable === true), restores full 1:1 index so measurement accuracy is 100% preserved.
  const pointCount = geom.attributes.position.count
  const isLargeCloud = pointCount > 350000

  useLayoutEffect(() => {
    if (!isLargeCloud) return
    if (pickable) {
      geom.setIndex(null)
    } else {
      const step = 2
      const lodCount = Math.ceil(pointCount / step)
      const indices = new Uint32Array(lodCount)
      for (let i = 0, idx = 0; idx < pointCount; i++, idx += step) {
        indices[i] = idx
      }
      geom.setIndex(new THREE.BufferAttribute(indices, 1))
    }
  }, [geom, isLargeCloud, pickable, pointCount])

  useEffect(() => {
    onReady()
    // NOTE: We intentionally do NOT call geom.dispose() or useLoader.clear() here.
    // R3F's useLoader manages the cached BufferGeometry lifecycle.
    // Calling useLoader.clear() on component unmount causes React StrictMode double-mount
    // to discard the parsed geometry, triggering a Suspense re-fetch loop and black-screen flicker.
  }, [onReady])

  return (
    <points
      ref={ref}
      visible={visible}
      frustumCulled={false}
      onClick={
        pickable
          ? (e: ThreeEvent<MouseEvent>) => {
              e.stopPropagation()
              onPick({ x: e.point.x, y: e.point.y, z: e.point.z })
            }
          : undefined
      }
      onPointerMove={
        pickable
          ? (e: ThreeEvent<PointerEvent>) => {
              e.stopPropagation()
              onHover({ x: e.point.x, y: e.point.y, z: e.point.z })
            }
          : undefined
      }
      onPointerOut={pickable ? () => onHover(null) : undefined}
    >
      <primitive object={geom} attach="geometry" />
      <pointsMaterial vertexColors size={size} sizeAttenuation={false} />
    </points>
  )
}
