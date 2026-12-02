// Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useRef } from 'react';

const SAMPLE_RATE = 16000;

// 512 samples = 32 ms of audio per WebSocket message.
const CAPTURE_CHUNK_SAMPLES = 512;

export const pcm16ToFloat = (buffer) => {
    const dataView = new DataView(buffer);
    const float32 = new Float32Array(Math.floor(buffer.byteLength / 2));
    for (let i = 0; i < float32.length; i++) {
        const int16 = dataView.getInt16(i * 2, true);
        float32[i] = int16 / 32768.0;
    }
    return float32;
};

const createAnalyser = (audioContext) => {
    const analyser = audioContext.createAnalyser();
    analyser.fftSize = 2048;
    analyser.smoothingTimeConstant = 0.85;
    return analyser;
};

/**
 * Owns the single AudioContext and microphone stream used for a session:
 * - mic -> capture worklet -> PCM16 chunks for the WebSocket
 * - incoming PCM -> playback worklet -> speakers
 * - analysers on both paths for the spectrum visualisation
 */
function useAudio() {
    const audioContextRef = useRef(null);
    const playbackNodeRef = useRef(null);
    const captureNodeRef = useRef(null);
    const micStreamRef = useRef(null);
    // AudioContext time at which the bot audio queued so far finishes playing.
    const playbackEndRef = useRef(0);

    const initAudio = async (onAudioCapture) => {
        const audioContext = new (window.AudioContext || window.webkitAudioContext)({
            sampleRate: SAMPLE_RATE
        });
        audioContextRef.current = audioContext;

        await audioContext.audioWorklet.addModule('/audio-processor.js');
        await audioContext.audioWorklet.addModule('/capture-processor.js');

        // Playback: worklet -> speakers, and -> analyser for the bot spectrum.
        const playbackNode = new AudioWorkletNode(audioContext, 'audio-processor');
        const botAnalyser = createAnalyser(audioContext);
        playbackNode.connect(audioContext.destination);
        playbackNode.connect(botAnalyser);
        playbackNodeRef.current = playbackNode;

        // Capture: one mic stream feeds both the encoder worklet and the mic spectrum.
        const stream = await navigator.mediaDevices.getUserMedia({
            audio: {
                sampleRate: SAMPLE_RATE,
                channelCount: 1,
                // Browser-side cleanup so background noise and the bot's own playback
                // don't trigger the server-side VAD.
                noiseSuppression: true,
                echoCancellation: true
            }
        });
        micStreamRef.current = stream;

        const micSource = audioContext.createMediaStreamSource(stream);
        const micAnalyser = createAnalyser(audioContext);
        micSource.connect(micAnalyser);

        const captureNode = new AudioWorkletNode(audioContext, 'capture-processor', {
            processorOptions: { chunkSamples: CAPTURE_CHUNK_SAMPLES }
        });
        captureNode.port.onmessage = (event) => onAudioCapture(event.data);
        micSource.connect(captureNode);

        // Keep the capture node in the rendered graph without making the mic audible.
        const mute = audioContext.createGain();
        mute.gain.value = 0;
        captureNode.connect(mute);
        mute.connect(audioContext.destination);
        captureNodeRef.current = captureNode;

        await audioContext.resume();

        return { micAnalyser, botAnalyser, sampleRate: audioContext.sampleRate };
    };

    const playChunk = (float32Array) => {
        playbackNodeRef.current?.port.postMessage({
            type: 'data',
            audio: float32Array
        });
        const ctx = audioContextRef.current;
        if (ctx) {
            playbackEndRef.current = Math.max(playbackEndRef.current, ctx.currentTime) + float32Array.length / ctx.sampleRate;
        }
    };

    const stopAudio = () => {
        playbackNodeRef.current?.port.postMessage({
            type: 'stop'
        });
        playbackEndRef.current = 0;
    };

    // Seconds until the bot audio queued so far has finished playing.
    const getPlaybackDelay = () => {
        const ctx = audioContextRef.current;
        return ctx ? Math.max(0, playbackEndRef.current - ctx.currentTime) : 0;
    };

    const cleanupAudio = () => {
        if (captureNodeRef.current) {
            captureNodeRef.current.port.onmessage = null;
            captureNodeRef.current.disconnect();
            captureNodeRef.current = null;
        }
        if (playbackNodeRef.current) {
            playbackNodeRef.current.disconnect();
            playbackNodeRef.current = null;
        }
        // Release the microphone so the browser's recording indicator turns off.
        micStreamRef.current?.getTracks().forEach(track => track.stop());
        micStreamRef.current = null;

        if (audioContextRef.current && audioContextRef.current.state !== 'closed') {
            audioContextRef.current.close();
        }
        audioContextRef.current = null;
        playbackEndRef.current = 0;
    };

    return [
        initAudio,
        playChunk,
        stopAudio,
        cleanupAudio,
        getPlaybackDelay,
    ];
};
export default useAudio;
