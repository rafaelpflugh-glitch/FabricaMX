import React, { useMemo } from "react";
import * as THREE from "three";
import { ClayMood, ClayPropType, ClaySceneType } from "../types";

/**
 * Generates a subtle tactile modeling-clay bump texture (fingerprints & soft matte dimples)
 * deterministically without external files.
 */
export function useClayBumpTexture(): THREE.CanvasTexture | null {
  return useMemo(() => {
    if (typeof document === "undefined") return null;
    const size = 256;
    const canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;

    ctx.fillStyle = "#808080";
    ctx.fillRect(0, 0, size, size);

    // Deterministic pseudo-random soft clay dimples
    let seed = 4219;
    const rand = () => {
      seed = (seed * 16807) % 2147483647;
      return (seed - 1) / 2147483646;
    };

    for (let i = 0; i < 650; i++) {
      const x = rand() * size;
      const y = rand() * size;
      const r = 2 + rand() * 9;
      const lum = Math.floor(110 + rand() * 36);
      const grad = ctx.createRadialGradient(x, y, 0, x, y, r);
      grad.addColorStop(0, `rgb(${lum},${lum},${lum})`);
      grad.addColorStop(1, "rgba(128,128,128,0)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(x, y, r, 0, Math.PI * 2);
      ctx.fill();
    }

    const tex = new THREE.CanvasTexture(canvas);
    tex.wrapS = THREE.RepeatWrapping;
    tex.wrapT = THREE.RepeatWrapping;
    tex.repeat.set(3, 3);
    tex.needsUpdate = true;
    return tex;
  }, []);
}

export const ClayMat: React.FC<{
  color: string;
  bumpMap?: THREE.CanvasTexture | null;
  roughness?: number;
  metalness?: number;
  emissive?: string;
  emissiveIntensity?: number;
}> = ({ color, bumpMap, roughness = 0.78, metalness = 0.02, emissive, emissiveIntensity = 0 }) => (
  <meshStandardMaterial
    color={color}
    roughness={roughness}
    metalness={metalness}
    bumpMap={bumpMap || undefined}
    bumpScale={bumpMap ? 0.022 : 0}
    emissive={emissive || "#000000"}
    emissiveIntensity={emissiveIntensity}
  />
);

export interface ClayCharacterProps {
  position?: [number, number, number];
  rotationY?: number;
  scale?: number;
  bodyColor: string;
  mood: ClayMood;
  timeSec: number;
  isTalking: boolean;
  bumpMap: THREE.CanvasTexture | null;
}

/**
 * Handcrafted Pixar/Stop-Motion style 3D Clay Character:
 * - Rounded clay pill torso, oversized expressive clay head, cute ears, blinking glossy eyes,
 *   dynamic mood eyebrows, speech-synced mouth, rosy cheeks, animated gesturing arms & clay shoes.
 */
export const ClayCharacter3D: React.FC<ClayCharacterProps> = ({
  position = [0, 0, 0],
  rotationY = 0,
  scale = 1,
  bodyColor,
  mood,
  timeSec,
  isTalking,
  bumpMap,
}) => {
  // Subtle stop-motion feel (quantized slightly to 15 steps/sec for organic claymation charm!)
  const t = Math.floor(timeSec * 18) / 18;
  const breath = Math.sin(t * 3.1) * 0.035;
  const bobY = Math.abs(Math.sin(t * 4.2)) * (mood === "happy" || mood === "rich" ? 0.14 : 0.05);
  const headTiltZ =
    mood === "thinking"
      ? 0.22 + Math.sin(t * 2.0) * 0.04
      : mood === "sad"
      ? -0.14
      : Math.sin(t * 2.6) * 0.07;
  const headNodX = mood === "sad" ? 0.2 : isTalking ? Math.sin(t * 11) * 0.05 : Math.sin(t * 2.1) * 0.03;

  // Natural eye blink every ~2.7 seconds
  const blinkCycle = timeSec % 2.75;
  const eyeScaleY = blinkCycle > 2.62 ? 0.12 : mood === "shocked" ? 1.28 : mood === "happy" ? 0.85 : 1.0;

  // Speech-synced mouth opening
  const talkOpen = isTalking ? 0.35 + Math.abs(Math.sin(timeSec * 19.5)) * 0.85 : 0.18;
  const mouthScaleY =
    mood === "shocked" || mood === "danger" ? Math.max(1.15, talkOpen * 1.3) : talkOpen;
  const mouthScaleX = mood === "shocked" ? 0.72 : mood === "happy" || mood === "rich" ? 1.25 : 0.95;

  // Eyebrow angle & height by mood
  const browY = mood === "shocked" ? 0.44 : mood === "angry" || mood === "danger" ? 0.28 : 0.36;
  const browTiltLeft =
    mood === "angry" || mood === "danger"
      ? -0.38
      : mood === "sad"
      ? 0.32
      : mood === "thinking"
      ? 0.22
      : 0.06;
  const browTiltRight =
    mood === "angry" || mood === "danger"
      ? 0.38
      : mood === "sad"
      ? -0.32
      : mood === "thinking"
      ? -0.05
      : -0.06;

  // Expressive arm poses (left arm extends to -X, right arm extends to +X; Z=0 hangs down, Z=-2.4/+2.4 raises UP!)
  const leftArmZ =
    mood === "shocked" || mood === "danger"
      ? -2.35 + Math.sin(t * 11) * 0.14
      : mood === "happy" || mood === "rich"
      ? -2.05 + Math.sin(t * 7.5) * 0.22
      : mood === "thinking"
      ? -0.45
      : -0.58 + Math.sin(t * 4.2) * 0.2;
  const rightArmZ =
    mood === "shocked" || mood === "danger"
      ? 2.35 - Math.sin(t * 11) * 0.14
      : mood === "happy" || mood === "rich"
      ? 2.05 - Math.sin(t * 7.5) * 0.22
      : mood === "thinking"
      ? 1.55
      : 0.58 - Math.sin(t * 4.2 + 1.4) * 0.2;

  const skinColor = "#F7D3BA";
  const cheekColor = "#FF8FA3";
  const shoeColor = "#1E293B";

  return (
    <group position={[position[0], position[1] + bobY, position[2]]} rotation={[0, rotationY, 0]} scale={scale}>
      {/* Torso (plump clay capsule) */}
      <mesh position={[0, 0.95, 0]} scale={[1 + breath * 0.6, 1 + breath, 1]} castShadow receiveShadow>
        <capsuleGeometry args={[0.52, 0.72, 16, 28]} />
        <ClayMat color={bodyColor} bumpMap={bumpMap} />
      </mesh>

      {/* Cute clay collar / neck */}
      <mesh position={[0, 1.56, 0]} castShadow>
        <cylinderGeometry args={[0.2, 0.26, 0.24, 18]} />
        <ClayMat color={skinColor} bumpMap={bumpMap} />
      </mesh>

      {/* Head group */}
      <group position={[0, 2.22, 0]} rotation={[headNodX, 0, headTiltZ]}>
        {/* Main sculpted clay head */}
        <mesh scale={[1.04, 1.0, 0.98]} castShadow receiveShadow>
          <sphereGeometry args={[0.72, 32, 32]} />
          <ClayMat color={skinColor} bumpMap={bumpMap} />
        </mesh>

        {/* Clay hair cap / swoop */}
        <mesh position={[0, 0.36, -0.06]} scale={[1.05, 0.74, 1.02]} castShadow>
          <sphereGeometry args={[0.7, 28, 24, 0, Math.PI * 2, 0, Math.PI * 0.58]} />
          <ClayMat color="#3B2314" bumpMap={bumpMap} roughness={0.82} />
        </mesh>
        {/* Cute hair tuft on top */}
        <mesh position={[0.14, 0.72, 0.18]} rotation={[0.3, 0.2, -0.45]} castShadow>
          <capsuleGeometry args={[0.13, 0.22, 10, 16]} />
          <ClayMat color="#3B2314" bumpMap={bumpMap} roughness={0.82} />
        </mesh>

        {/* Ears */}
        <mesh position={[-0.71, -0.02, 0]} scale={[0.55, 0.8, 0.6]} castShadow>
          <sphereGeometry args={[0.2, 16, 16]} />
          <ClayMat color={skinColor} bumpMap={bumpMap} />
        </mesh>
        <mesh position={[0.71, -0.02, 0]} scale={[0.55, 0.8, 0.6]} castShadow>
          <sphereGeometry args={[0.2, 16, 16]} />
          <ClayMat color={skinColor} bumpMap={bumpMap} />
        </mesh>

        {/* Nose */}
        <mesh position={[0, -0.04, 0.71]} scale={[1.0, 0.88, 0.9]} castShadow>
          <sphereGeometry args={[0.11, 16, 16]} />
          <ClayMat color="#F1BEA0" bumpMap={bumpMap} />
        </mesh>

        {/* Rosy clay cheeks */}
        <mesh position={[-0.4, -0.15, 0.58]} scale={[1.1, 0.7, 0.4]}>
          <sphereGeometry args={[0.14, 14, 14]} />
          <ClayMat color={cheekColor} roughness={0.85} />
        </mesh>
        <mesh position={[0.4, -0.15, 0.58]} scale={[1.1, 0.7, 0.4]}>
          <sphereGeometry args={[0.14, 14, 14]} />
          <ClayMat color={cheekColor} roughness={0.85} />
        </mesh>

        {/* Expressive Eyes (sclera + glossy pupil + specular catchlight) */}
        {[-0.25, 0.25].map((ex, i) => (
          <group key={i} position={[ex, 0.1, 0.62]} scale={[1, eyeScaleY, 1]}>
            <mesh>
              <sphereGeometry args={[0.145, 20, 20]} />
              <meshStandardMaterial color="#FFFFFF" roughness={0.22} />
            </mesh>
            <mesh position={[0, 0, 0.085]}>
              <sphereGeometry args={[0.082, 18, 18]} />
              <meshStandardMaterial color="#0F172A" roughness={0.1} metalness={0.15} />
            </mesh>
            <mesh position={[0.032, 0.036, 0.148]}>
              <sphereGeometry args={[0.026, 10, 10]} />
              <meshBasicMaterial color="#FFFFFF" />
            </mesh>
          </group>
        ))}

        {/* Dynamic Mood Eyebrows (horizontal clay capsules!) */}
        <mesh position={[-0.26, browY, 0.65]} rotation={[0, 0.12, Math.PI / 2 + browTiltLeft]} castShadow>
          <capsuleGeometry args={[0.044, 0.19, 8, 12]} />
          <ClayMat color="#29170D" bumpMap={bumpMap} />
        </mesh>
        <mesh position={[0.26, browY, 0.65]} rotation={[0, -0.12, Math.PI / 2 + browTiltRight]} castShadow>
          <capsuleGeometry args={[0.044, 0.19, 8, 12]} />
          <ClayMat color="#29170D" bumpMap={bumpMap} />
        </mesh>

        {/* Speech-synced Clay Mouth */}
        <mesh position={[0, -0.3, 0.65]} scale={[mouthScaleX, mouthScaleY, 0.55]}>
          <sphereGeometry args={[0.13, 18, 18]} />
          <meshStandardMaterial color="#6B1D2F" roughness={0.45} />
        </mesh>
        {/* Tiny tongue hint when open */}
        {mouthScaleY > 0.55 && (
          <mesh position={[0, -0.35, 0.68]} scale={[0.7, 0.4, 0.4]}>
            <sphereGeometry args={[0.09, 12, 12]} />
            <meshStandardMaterial color="#FB7185" roughness={0.5} />
          </mesh>
        )}

        {/* Mood Accessories! */}
        {mood === "rich" && (
          <group position={[0, 0.72, 0.05]} rotation={[0.12, 0, -0.08]}>
            {/* Golden Clay Crown */}
            <mesh castShadow>
              <cylinderGeometry args={[0.36, 0.3, 0.28, 6]} />
              <ClayMat color="#FACC15" bumpMap={bumpMap} roughness={0.35} metalness={0.55} />
            </mesh>
          </group>
        )}
        {mood === "thinking" && (
          <group position={[0, 0.1, 0.72]}>
            {/* Round Smart Clay Glasses */}
            <mesh position={[-0.25, 0, 0]}>
              <torusGeometry args={[0.18, 0.028, 12, 24]} />
              <ClayMat color="#0F172A" roughness={0.3} />
            </mesh>
            <mesh position={[0.25, 0, 0]}>
              <torusGeometry args={[0.18, 0.028, 12, 24]} />
              <ClayMat color="#0F172A" roughness={0.3} />
            </mesh>
            <mesh position={[0, 0, 0]} rotation={[0, 0, Math.PI / 2]}>
              <cylinderGeometry args={[0.022, 0.022, 0.16, 8]} />
              <ClayMat color="#0F172A" roughness={0.3} />
            </mesh>
          </group>
        )}
        {mood === "danger" && (
          /* Sweat drop! */
          <mesh position={[0.56, 0.32, 0.42]} scale={[0.7, 1.25, 0.7]}>
            <sphereGeometry args={[0.1, 14, 14]} />
            <meshStandardMaterial color="#38BDF8" roughness={0.15} metalness={0.1} />
          </mesh>
        )}
      </group>

      {/* Left Arm + Clay Hand (pivots at shoulder, hangs down along -Y) */}
      <group position={[-0.56, 1.28, 0.08]} rotation={[0.15, 0, leftArmZ]}>
        <mesh position={[0, -0.34, 0]} castShadow>
          <capsuleGeometry args={[0.145, 0.52, 12, 18]} />
          <ClayMat color={bodyColor} bumpMap={bumpMap} />
        </mesh>
        <mesh position={[0, -0.7, 0.04]} castShadow>
          <sphereGeometry args={[0.175, 16, 16]} />
          <ClayMat color={skinColor} bumpMap={bumpMap} />
        </mesh>
      </group>

      {/* Right Arm + Clay Hand */}
      <group position={[0.56, 1.28, 0.08]} rotation={[0.15, 0, rightArmZ]}>
        <mesh position={[0, -0.34, 0]} castShadow>
          <capsuleGeometry args={[0.145, 0.52, 12, 18]} />
          <ClayMat color={bodyColor} bumpMap={bumpMap} />
        </mesh>
        <mesh position={[0, -0.7, 0.04]} castShadow>
          <sphereGeometry args={[0.175, 16, 16]} />
          <ClayMat color={skinColor} bumpMap={bumpMap} />
        </mesh>
      </group>

      {/* Legs + Clay Shoes */}
      {[-0.24, 0.24].map((lx, idx) => (
        <group key={idx} position={[lx, 0.25, 0]}>
          <mesh position={[0, 0.12, 0]} castShadow>
            <capsuleGeometry args={[0.15, 0.32, 10, 16]} />
            <ClayMat color="#334155" bumpMap={bumpMap} />
          </mesh>
          <mesh position={[0, -0.14, 0.1]} scale={[1.0, 0.72, 1.45]} castShadow receiveShadow>
            <sphereGeometry args={[0.19, 16, 16]} />
            <ClayMat color={shoeColor} bumpMap={bumpMap} />
          </mesh>
        </group>
      ))}
    </group>
  );
};

/**
 * Floating 3D Clay Props & Mini-Diorama Elements (coins, money, brain, heart, charts, warning, rocket, clock...)
 */
export const ClayProp3D: React.FC<{
  prop: ClayPropType;
  sceneType: ClaySceneType;
  timeSec: number;
  enterProgress: number;
  bumpMap: THREE.CanvasTexture | null;
}> = ({ prop, sceneType, timeSec, enterProgress, bumpMap }) => {
  const spin = timeSec * 1.8;
  const floatY = Math.sin(timeSec * 2.8) * 0.16;
  const s = Math.max(0.001, enterProgress);

  // Special full-stage diorama scenes first!
  if (sceneType === "chart_moon" || sceneType === "chart_crash") {
    const isUp = sceneType === "chart_moon";
    const heights = isUp ? [0.45, 0.85, 1.35, 2.05, 2.85] : [2.6, 2.1, 1.45, 0.85, 0.35];
    const barColor = isUp ? "#22C55E" : "#EF4444";
    return (
      <group position={[1.35, 0.05, -0.35]} rotation={[0, -0.32, 0]} scale={s}>
        {heights.map((h, i) => {
          const grownH = Math.max(0.15, h * Math.min(1, enterProgress * (1.3 - i * 0.1)));
          return (
            <mesh key={i} position={[(i - 2) * 0.56, grownH / 2, 0]} castShadow receiveShadow>
              <boxGeometry args={[0.42, grownH, 0.42]} />
              <ClayMat
                color={i === 4 ? (isUp ? "#4ADE80" : "#F87171") : barColor}
                bumpMap={bumpMap}
                emissive={barColor}
                emissiveIntensity={i === 4 ? 0.25 : 0.05}
              />
            </mesh>
          );
        })}
      </group>
    );
  }

  if (sceneType === "money_rain") {
    const coins = [
      [-1.7, 3.1, -0.6, 0.0],
      [1.65, 2.8, -0.4, 1.1],
      [-1.2, 1.8, 0.4, 2.2],
      [1.35, 3.7, -0.2, 3.3],
      [0.15, 3.9, -0.8, 0.7],
      [1.85, 1.6, 0.2, 1.9],
    ];
    return (
      <group scale={s}>
        {coins.map(([cx, cy, cz, phase], i) => {
          const yCycle = ((cy - timeSec * 0.9 + phase) % 3.6 + 3.6) % 3.6 + 0.6;
          return (
            <mesh key={i} position={[cx, yCycle, cz]} rotation={[Math.PI / 2, spin + phase, 0.3]} castShadow>
              <cylinderGeometry args={[0.32, 0.32, 0.09, 24]} />
              <ClayMat color="#FACC15" bumpMap={bumpMap} roughness={0.32} metalness={0.55} />
            </mesh>
          );
        })}
        {/* Stack of green clay bills on right */}
        <group position={[1.45, 0.55 + floatY * 0.5, 0.2]} rotation={[0.15, -0.4 + spin * 0.2, 0.08]}>
          {[0, 0.2, 0.4].map((dy, j) => (
            <mesh key={j} position={[0, dy, 0]} castShadow>
              <boxGeometry args={[1.15, 0.16, 0.62]} />
              <ClayMat color="#22C55E" bumpMap={bumpMap} />
            </mesh>
          ))}
          <mesh position={[0, 0.2, 0]} castShadow>
            <boxGeometry args={[0.26, 0.62, 0.66]} />
            <ClayMat color="#FACC15" bumpMap={bumpMap} />
          </mesh>
        </group>
      </group>
    );
  }

  // Hero floating clay prop positioned gracefully to the right of the character
  const heroPos: [number, number, number] = [1.55, 2.05 + floatY, 0.15];

  switch (prop) {
    case "coin":
      return (
        <group position={heroPos} rotation={[0.25, spin, 0.15]} scale={s}>
          <mesh rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.68, 0.68, 0.16, 32]} />
            <ClayMat color="#FACC15" bumpMap={bumpMap} roughness={0.3} metalness={0.6} />
          </mesh>
          <mesh rotation={[Math.PI / 2, 0, 0]}>
            <torusGeometry args={[0.52, 0.05, 12, 32]} />
            <ClayMat color="#FEF08A" roughness={0.25} metalness={0.5} />
          </mesh>
        </group>
      );

    case "money_stack":
      return (
        <group position={heroPos} rotation={[0.22, -0.35 + Math.sin(timeSec * 1.4) * 0.25, 0.12]} scale={s}>
          {[0, 0.22, 0.44].map((dy, idx) => (
            <mesh key={idx} position={[0, dy - 0.22, 0]} castShadow>
              <boxGeometry args={[1.28, 0.18, 0.68]} />
              <ClayMat color="#16A34A" bumpMap={bumpMap} />
            </mesh>
          ))}
          <mesh castShadow>
            <boxGeometry args={[0.28, 0.68, 0.72]} />
            <ClayMat color="#FACC15" bumpMap={bumpMap} />
          </mesh>
        </group>
      );

    case "brain": {
      const pulse = 1 + Math.sin(timeSec * 5.2) * 0.06;
      return (
        <group position={heroPos} rotation={[0.1, spin * 0.5, 0]} scale={s * pulse}>
          {[
            [-0.24, 0.12, 0],
            [0.24, 0.12, 0],
            [-0.2, -0.14, 0.12],
            [0.2, -0.14, 0.12],
            [0, 0.24, -0.1],
            [0, -0.02, -0.18],
          ].map(([bx, by, bz], idx) => (
            <mesh key={idx} position={[bx, by, bz]} castShadow>
              <sphereGeometry args={[0.34, 22, 22]} />
              <ClayMat color="#F472B6" bumpMap={bumpMap} emissive="#EC4899" emissiveIntensity={0.18} />
            </mesh>
          ))}
        </group>
      );
    }

    case "heart": {
      const beat = 1 + Math.pow(Math.max(0, Math.sin(timeSec * 6.5)), 4) * 0.16;
      return (
        <group position={heroPos} rotation={[0, Math.sin(timeSec * 1.5) * 0.35, 0]} scale={s * beat}>
          <mesh position={[-0.24, 0.16, 0]} castShadow>
            <sphereGeometry args={[0.36, 22, 22]} />
            <ClayMat color="#EF4444" bumpMap={bumpMap} roughness={0.45} />
          </mesh>
          <mesh position={[0.24, 0.16, 0]} castShadow>
            <sphereGeometry args={[0.36, 22, 22]} />
            <ClayMat color="#EF4444" bumpMap={bumpMap} roughness={0.45} />
          </mesh>
          <mesh position={[0, -0.22, 0]} rotation={[Math.PI, 0, 0]} castShadow>
            <coneGeometry args={[0.53, 0.68, 24]} />
            <ClayMat color="#EF4444" bumpMap={bumpMap} roughness={0.45} />
          </mesh>
        </group>
      );
    }

    case "clock":
      return (
        <group position={heroPos} rotation={[0.1, -0.25, Math.sin(timeSec * 14) * 0.08]} scale={s}>
          <mesh rotation={[Math.PI / 2, 0, 0]} castShadow>
            <cylinderGeometry args={[0.62, 0.62, 0.22, 32]} />
            <ClayMat color="#EF4444" bumpMap={bumpMap} />
          </mesh>
          <mesh position={[0, 0, 0.12]} rotation={[Math.PI / 2, 0, 0]}>
            <cylinderGeometry args={[0.5, 0.5, 0.04, 32]} />
            <ClayMat color="#F8FAFC" roughness={0.5} />
          </mesh>
          {/* Twin bells */}
          <mesh position={[-0.45, 0.55, 0]} castShadow>
            <sphereGeometry args={[0.2, 16, 16]} />
            <ClayMat color="#FACC15" bumpMap={bumpMap} roughness={0.35} metalness={0.5} />
          </mesh>
          <mesh position={[0.45, 0.55, 0]} castShadow>
            <sphereGeometry args={[0.2, 16, 16]} />
            <ClayMat color="#FACC15" bumpMap={bumpMap} roughness={0.35} metalness={0.5} />
          </mesh>
          {/* Spinning clock hands */}
          <group position={[0, 0, 0.16]} rotation={[0, 0, -timeSec * 4.5]}>
            <mesh position={[0, 0.16, 0]}>
              <boxGeometry args={[0.06, 0.36, 0.04]} />
              <ClayMat color="#0F172A" />
            </mesh>
          </group>
        </group>
      );

    case "warning":
      return (
        <group position={heroPos} rotation={[0.12, Math.sin(timeSec * 2) * 0.3, 0]} scale={s}>
          <mesh castShadow>
            <coneGeometry args={[0.72, 1.15, 3]} />
            <ClayMat color="#FACC15" bumpMap={bumpMap} emissive="#F59E0B" emissiveIntensity={0.22} />
          </mesh>
          <mesh position={[0, 0.08, 0.38]}>
            <capsuleGeometry args={[0.07, 0.28, 8, 12]} />
            <ClayMat color="#0F172A" />
          </mesh>
          <mesh position={[0, -0.24, 0.44]}>
            <sphereGeometry args={[0.08, 12, 12]} />
            <ClayMat color="#0F172A" />
          </mesh>
        </group>
      );

    case "credit_card":
      return (
        <group position={heroPos} rotation={[0.18, -0.35 + Math.sin(timeSec * 1.6) * 0.35, 0.1]} scale={s}>
          <mesh castShadow>
            <boxGeometry args={[1.32, 0.84, 0.1]} />
            <ClayMat color="#1E293B" bumpMap={bumpMap} roughness={0.4} metalness={0.25} />
          </mesh>
          <mesh position={[-0.36, 0.06, 0.06]}>
            <boxGeometry args={[0.26, 0.2, 0.03]} />
            <ClayMat color="#FACC15" roughness={0.25} metalness={0.7} />
          </mesh>
          <mesh position={[0.22, -0.22, 0.06]}>
            <boxGeometry args={[0.62, 0.1, 0.03]} />
            <ClayMat color="#38BDF8" />
          </mesh>
        </group>
      );

    case "phone":
      return (
        <group position={heroPos} rotation={[0.1, -0.3 + Math.sin(timeSec * 1.8) * 0.25, 0.08]} scale={s}>
          <mesh castShadow>
            <boxGeometry args={[0.74, 1.32, 0.12]} />
            <ClayMat color="#0F172A" bumpMap={bumpMap} roughness={0.4} />
          </mesh>
          <mesh position={[0, 0, 0.065]}>
            <boxGeometry args={[0.62, 1.16, 0.02]} />
            <ClayMat color="#38BDF8" emissive="#0EA5E9" emissiveIntensity={0.45} roughness={0.2} />
          </mesh>
        </group>
      );

    case "rocket":
      return (
        <group position={heroPos} rotation={[0.12, spin * 0.7, -0.28]} scale={s}>
          <mesh castShadow>
            <capsuleGeometry args={[0.32, 0.76, 14, 24]} />
            <ClayMat color="#F8FAFC" bumpMap={bumpMap} />
          </mesh>
          <mesh position={[0, 0.65, 0]} castShadow>
            <coneGeometry args={[0.32, 0.45, 24]} />
            <ClayMat color="#EF4444" bumpMap={bumpMap} />
          </mesh>
          <mesh position={[0, 0.12, 0.28]}>
            <sphereGeometry args={[0.14, 16, 16]} />
            <ClayMat color="#38BDF8" roughness={0.2} />
          </mesh>
          <mesh position={[0, -0.68, 0]} scale={[1, 1 + Math.sin(timeSec * 22) * 0.25, 1]}>
            <coneGeometry args={[0.22, 0.46, 16]} />
            <ClayMat color="#FB923C" emissive="#F97316" emissiveIntensity={0.7} />
          </mesh>
        </group>
      );

    case "shield":
      return (
        <group position={heroPos} rotation={[0.1, Math.sin(timeSec * 1.6) * 0.35, 0]} scale={s}>
          <mesh castShadow>
            <cylinderGeometry args={[0.62, 0.42, 0.16, 6]} />
            <ClayMat color="#22D3EE" bumpMap={bumpMap} roughness={0.38} metalness={0.35} />
          </mesh>
        </group>
      );

    case "lightbulb":
    default: {
      const glow = 0.45 + Math.sin(timeSec * 5) * 0.2;
      return (
        <group position={heroPos} rotation={[0.1, spin * 0.4, 0.12]} scale={s}>
          <mesh position={[0, 0.18, 0]} castShadow>
            <sphereGeometry args={[0.48, 26, 26]} />
            <ClayMat color="#FDE047" bumpMap={bumpMap} emissive="#FACC15" emissiveIntensity={glow} roughness={0.3} />
          </mesh>
          <mesh position={[0, -0.35, 0]} castShadow>
            <cylinderGeometry args={[0.24, 0.2, 0.34, 18]} />
            <ClayMat color="#94A3B8" bumpMap={bumpMap} roughness={0.45} metalness={0.5} />
          </mesh>
        </group>
      );
    }
  }
};
