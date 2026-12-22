import React from "react";
import {
  AbsoluteFill,
  Audio,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import { ThreeCanvas } from "@remotion/three";
import { useThree } from "@react-three/fiber";
import { ChannelHeader } from "../components/ChannelHeader";
import { KineticCaptions } from "../components/KineticCaptions";
import { ClayCharacter3D, ClayProp3D, useClayBumpTexture } from "../components/ClayModels3D";
import { ClayBgTheme, ClayExplainer3DProps, ClaySceneBeat } from "../types";

const resolveSrc = (src?: string): string => {
  if (!src) return "";
  if (src.startsWith("http://") || src.startsWith("https://") || src.startsWith("data:")) return src;
  return staticFile(src.replace(/^\/+/, ""));
};

const BG_THEMES: Record<
  ClayBgTheme,
  { css: string; floor: string; rim: string; accent: string }
> = {
  warm_studio: {
    css: "radial-gradient(circle at 50% 34%, #2E2246 0%, #141226 68%, #0B0A14 100%)",
    floor: "#241D38",
    rim: "#F59E0B",
    accent: "#FACC15",
  },
  dark_money: {
    css: "radial-gradient(circle at 50% 34%, #0E3325 0%, #091B17 65%, #060D0C 100%)",
    floor: "#102820",
    rim: "#22C55E",
    accent: "#4ADE80",
  },
  medical_mint: {
    css: "radial-gradient(circle at 50% 34%, #0E3446 0%, #0A1D2B 68%, #060E16 100%)",
    floor: "#112838",
    rim: "#38BDF8",
    accent: "#22D3EE",
  },
  danger_crimson: {
    css: "radial-gradient(circle at 50% 34%, #451420 0%, #200A12 68%, #0F060A 100%)",
    floor: "#2C1018",
    rim: "#FB7185",
    accent: "#F87171",
  },
  deep_violet: {
    css: "radial-gradient(circle at 50% 34%, #311B57 0%, #160E2B 68%, #0B0716 100%)",
    floor: "#221540",
    rim: "#C084FC",
    accent: "#E879F9",
  },
};

const ClayCameraRig: React.FC<{
  localTime: number;
  isWide: boolean;
  sceneIdx: number;
}> = ({ localTime, isWide, sceneIdx }) => {
  const { camera } = useThree();
  const baseZ = isWide ? 6.6 : 9.8;
  const dir = sceneIdx % 2 === 0 ? 1 : -1;
  const camX = Math.sin(localTime * 0.65) * 0.36 * dir;
  const camY = 2.2 + Math.sin(localTime * 0.9) * 0.08;
  const camZ = baseZ - Math.min(0.6, localTime * 0.08);

  camera.position.set(camX, camY, camZ);
  camera.lookAt(0.15, 1.65, 0);
  return null;
};

const ClayStage3D: React.FC<{
  scene: ClaySceneBeat;
  sceneIdx: number;
  timeSec: number;
  localTime: number;
  enterProgress: number;
  isTalking: boolean;
  isWide: boolean;
}> = ({ scene, sceneIdx, timeSec, localTime, enterProgress, isTalking, isWide }) => {
  const bumpMap = useClayBumpTexture();
  const theme = BG_THEMES[scene.bgTheme] || BG_THEMES.warm_studio;
  const isTwo = scene.sceneType === "two_characters";

  // Smooth spring entrance for character & pedestal
  const charScale = 0.72 + 0.28 * enterProgress;
  const charY = (1 - enterProgress) * -0.5;

  return (
    <>
      <ClayCameraRig localTime={localTime} isWide={isWide} sceneIdx={sceneIdx} />

      {/* 3-Point Warm Pixar Claymation Studio Lighting */}
      <hemisphereLight args={["#FFF9F0", "#2A2548", 1.25]} />
      <directionalLight
        position={[4.5, 7.5, 6.2]}
        intensity={1.75}
        color="#FFF5E6"
        castShadow
        shadow-mapSize-width={1024}
        shadow-mapSize-height={1024}
      />
      <pointLight position={[-4.2, 3.8, 3.2]} intensity={1.35} color={theme.rim} distance={16} />
      <pointLight position={[3.6, 2.8, 2.5]} intensity={0.85} color="#FFF4E0" distance={14} />

      {/* Tactile Matte Clay Pedestal / Stage */}
      <mesh position={[0, -0.22, 0]} receiveShadow>
        <cylinderGeometry args={[3.4, 3.7, 0.45, 48]} />
        <meshStandardMaterial color={theme.floor} roughness={0.86} metalness={0.04} />
      </mesh>
      {/* Glowing Studio Pedestal Ring */}
      <mesh position={[0, 0.01, 0]} rotation={[-Math.PI / 2, 0, 0]}>
        <ringGeometry args={[3.15, 3.32, 48]} />
        <meshBasicMaterial color={theme.rim} transparent opacity={0.55} />
      </mesh>

      {/* Main Clay Character (or Two Debating Clay Characters!) */}
      {isTwo ? (
        <>
          <ClayCharacter3D
            position={[-1.12, charY, 0.1]}
            rotationY={0.38}
            scale={charScale * 0.96}
            bodyColor={scene.clayColor || "#FF6B6B"}
            mood={scene.mood}
            timeSec={timeSec}
            isTalking={isTalking}
            bumpMap={bumpMap}
          />
          <ClayCharacter3D
            position={[1.18, charY, -0.05]}
            rotationY={-0.42}
            scale={charScale * 0.96}
            bodyColor={scene.secondaryColor || "#22C55E"}
            mood={scene.mood === "sad" || scene.mood === "danger" ? "rich" : "thinking"}
            timeSec={timeSec + 0.7}
            isTalking={!isTalking}
            bumpMap={bumpMap}
          />
        </>
      ) : (
        <>
          <ClayCharacter3D
            position={[-0.68, charY, 0.25]}
            rotationY={0.22}
            scale={charScale * 1.08}
            bodyColor={scene.clayColor || "#4ECDC4"}
            mood={scene.mood}
            timeSec={timeSec}
            isTalking={isTalking}
            bumpMap={bumpMap}
          />
          <ClayProp3D
            prop={scene.prop || "lightbulb"}
            sceneType={scene.sceneType}
            timeSec={timeSec}
            enterProgress={enterProgress}
            bumpMap={bumpMap}
          />
        </>
      )}
    </>
  );
};

export const ClayExplainer3D: React.FC<ClayExplainer3DProps> = (props) => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const timeSec = frame / fps;
  const isWide = width > height;

  const scenes: ClaySceneBeat[] =
    props.scenes && props.scenes.length > 0
      ? props.scenes
      : [
          {
            startSec: 0,
            endSec: props.durationSec || 10,
            headline: props.hookTitle || "WHY 90% STAY BROKE",
            statNumber: "$47,000",
            mood: "shocked",
            sceneType: "money_rain",
            prop: "money_stack",
            clayColor: "#FF6B6B",
            bgTheme: "dark_money",
          },
        ];

  let activeIdx = scenes.findIndex((s) => timeSec >= s.startSec && timeSec < s.endSec);
  if (activeIdx === -1) {
    activeIdx = timeSec >= scenes[scenes.length - 1].startSec ? scenes.length - 1 : 0;
  }
  const activeScene = scenes[activeIdx];
  const localFrame = Math.max(0, frame - Math.round(activeScene.startSec * fps));
  const localTime = localFrame / fps;

  const enterSpring = spring({
    frame: localFrame,
    fps,
    config: { damping: 13, stiffness: 170, mass: 0.85 },
  });

  // Check if narrator is actively pronouncing a word at current timestamp (drives clay mouth!)
  const isTalking = (props.words || []).some((w) => timeSec >= w.start - 0.04 && timeSec <= w.end + 0.06);

  const theme = BG_THEMES[activeScene.bgTheme] || BG_THEMES.warm_studio;
  const headlineY = interpolate(enterSpring, [0, 1], [-36, 0]);
  const statScale = spring({
    frame: Math.max(0, localFrame - 6),
    fps,
    config: { damping: 11, stiffness: 210 },
  });

  return (
    <AbsoluteFill style={{ background: theme.css }}>
      {/* Soft ambient radial studio glow */}
      <div
        style={{
          position: "absolute",
          inset: 0,
          background: `radial-gradient(circle at 50% 42%, ${theme.rim}26 0%, transparent 62%)`,
          pointerEvents: "none",
        }}
      />

      {/* Real Hardware-Accelerated 3D Claymation Canvas */}
      <ThreeCanvas
        width={width}
        height={height}
        shadows
        camera={{ fov: isWide ? 36 : 42, near: 0.1, far: 100 }}
        style={{ width: "100%", height: "100%" }}
      >
        <ClayStage3D
          scene={activeScene}
          sceneIdx={activeIdx}
          timeSec={timeSec}
          localTime={localTime}
          enterProgress={enterSpring}
          isTalking={isTalking}
          isWide={isWide}
        />
      </ThreeCanvas>

      {/* Channel Header Pill */}
      <ChannelHeader
        channelName={props.channelName}
        channelHandle={props.channelHandle}
        logoSrc={props.logoSrc}
        accentColor={theme.accent}
      />

      {/* Top Kinetic Scene Headline + Optional Big Pop-in Stat Counter */}
      <div
        style={{
          position: "absolute",
          top: isWide ? 82 : 215,
          left: 48,
          right: 48,
          display: "flex",
          flexDirection: "column",
          alignItems: "center",
          gap: 14,
          transform: `translateY(${headlineY}px)`,
          opacity: enterSpring,
          pointerEvents: "none",
        }}
      >
        {activeScene.headline && (
          <div
            style={{
              padding: isWide ? "10px 28px" : "12px 30px",
              borderRadius: 20,
              background: "rgba(9, 13, 24, 0.84)",
              border: `3px solid ${theme.accent}`,
              boxShadow: `0 12px 34px rgba(0,0,0,0.65), 0 0 26px ${theme.accent}44`,
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: isWide ? 44 : 50,
              color: "#FFFFFF",
              textTransform: "uppercase",
              letterSpacing: 1.5,
              textAlign: "center",
            }}
          >
            {activeScene.headline}
          </div>
        )}

        {activeScene.statNumber && (
          <div
            style={{
              transform: `scale(${0.4 + 0.6 * statScale})`,
              opacity: statScale,
              fontFamily: "Impact, 'Arial Black', sans-serif",
              fontSize: isWide ? 76 : 92,
              color: "#FACC15",
              WebkitTextStroke: "4px #000000",
              paintOrder: "stroke fill",
              textShadow: "0 12px 32px rgba(0,0,0,0.85)",
              letterSpacing: 1.2,
            }}
          >
            {activeScene.statNumber}
          </div>
        )}
      </div>

      {/* Subtle SFX on every scene cut */}
      {scenes.map((sc, i) => {
        if (i === 0) return null;
        const startF = Math.round(sc.startSec * fps);
        return (
          <React.Fragment key={i}>
            {props.sfxWhooshSrc && (
              <Sequence from={startF} durationInFrames={Math.round(fps * 0.5)}>
                <Audio src={resolveSrc(props.sfxWhooshSrc)} volume={0.32} />
              </Sequence>
            )}
            {sc.statNumber && props.sfxDingSrc && (
              <Sequence from={startF + 6} durationInFrames={Math.round(fps * 0.6)}>
                <Audio src={resolveSrc(props.sfxDingSrc)} volume={0.38} />
              </Sequence>
            )}
          </React.Fragment>
        );
      })}

      {/* Spring-animated Kinetic Word-by-Word Captions */}
      <KineticCaptions
        words={props.words || []}
        accentColor={theme.accent}
        yPercent={isWide ? 84 : 80}
      />

      {/* Narration + Background Music */}
      {props.narrationAudioSrc && <Audio src={resolveSrc(props.narrationAudioSrc)} volume={1.0} />}
      {props.musicAudioSrc && (
        <Audio src={resolveSrc(props.musicAudioSrc)} volume={props.musicVolume ?? 0.14} loop />
      )}
    </AbsoluteFill>
  );
};
