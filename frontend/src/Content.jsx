// Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState, useRef, useEffect } from 'react';
import { Navbar, Nav, Modal, Button, Form } from 'react-bootstrap';
import { fetchAuthSession } from 'aws-amplify/auth';

import './App.css';
import useAudio, { pcm16ToFloat } from './audio.js'
import Spectrum from './Spectrum.jsx';

const PIPELINES = [
    {
        value: 'transcribe-polly',
        label: 'Transcribe and Polly',
        languages: [
            { value: 'english', label: 'English' },
            { value: 'hindi', label: 'Hindi' }
        ]
    },
    {
        value: 'smallest',
        label: 'Smallest.ai',
        // Multilingual options detect the language of each utterance and reply in it
        // (must match SMALLEST_MULTILINGUAL in backend/main.py).
        languages: [
            { value: 'multi-north', label: 'Multilingual: English, Hindi, Gujarati, Marathi, Bengali, Odia' },
            { value: 'multi-south', label: 'Multilingual: English, Tamil, Telugu, Kannada, Malayalam (beta)' },
            { value: 'english', label: 'English' },
            { value: 'hindi', label: 'Hindi' },
            { value: 'bengali', label: 'Bengali' },
            { value: 'gujarati', label: 'Gujarati' },
            { value: 'kannada', label: 'Kannada' },
            { value: 'malayalam', label: 'Malayalam' },
            { value: 'marathi', label: 'Marathi' },
            { value: 'odia', label: 'Odia' },
            { value: 'punjabi', label: 'Punjabi' },
            { value: 'tamil', label: 'Tamil' },
            { value: 'telugu', label: 'Telugu' },
        ]
    },
    {
        value: 'novasonic',
        label: 'Nova sonic',
        languages: [
            { value: 'multi', label: 'Multilingual: English, Hindi' },
            { value: 'english', label: 'English' },
            { value: 'hindi', label: 'Hindi' },
        ],
        // Must match NOVA_SONIC_VOICES in backend/main.py. The first voice is the default.
        voices: {
            english: [
                { value: 'kiara', label: 'Kiara (female, Indian English)' },
                { value: 'arjun', label: 'Arjun (male, Indian English)' },
                { value: 'tiffany', label: 'Tiffany (female, US English)' },
                { value: 'matthew', label: 'Matthew (male, US English)' },
                { value: 'amy', label: 'Amy (female, British English)' },
                { value: 'olivia', label: 'Olivia (female, Australian English)' },
            ],
            hindi: [
                { value: 'kiara', label: 'Kiara (female)' },
                { value: 'arjun', label: 'Arjun (male)' },
                { value: 'tiffany', label: 'Tiffany (female, multilingual)' },
                { value: 'matthew', label: 'Matthew (male, multilingual)' },
            ],
            multi: [
                { value: 'kiara', label: 'Kiara (female, Indian English and Hindi)' },
                { value: 'arjun', label: 'Arjun (male, Indian English and Hindi)' },
                { value: 'tiffany', label: 'Tiffany (female, multilingual)' },
                { value: 'matthew', label: 'Matthew (male, multilingual)' },
            ],
        }
    }
];

const DEFAULT_SETTINGS = {
    pipeline: PIPELINES[0].value,
    language: PIPELINES[0].languages[0].value,
    voice: null
};

const getPipeline = (value) => PIPELINES.find(pipeline => pipeline.value === value);

const getVoices = (pipelineValue, language) => getPipeline(pipelineValue)?.voices?.[language] ?? [];

// Keeps language and voice valid for the selected pipeline (also repairs stale saved settings).
const normalizeSettings = (settings) => {
    const pipeline = getPipeline(settings?.pipeline) ?? PIPELINES[0];
    const language = pipeline.languages.some(l => l.value === settings?.language)
        ? settings.language
        : pipeline.languages[0].value;
    const voices = getVoices(pipeline.value, language);
    const voice = voices.length === 0
        ? null
        : (voices.some(v => v.value === settings?.voice) ? settings.voice : voices[0].value);
    return { pipeline: pipeline.value, language, voice };
};

function Content({ signOut, user, apiUrl }) {
    const [headerVisible, setHeaderVisible] = useState(true);
    const [isEngaged, setEngaged] = useState(false);
    const [showSettings, setShowSettings] = useState(false);
    const [settings, setSettings] = useState(() => {
        const savedSettings = localStorage.getItem('settings');
        if (savedSettings) {
            try {
                return normalizeSettings(JSON.parse(savedSettings));
            } catch (error) {
                console.error('Error loading settings from localStorage:', error);
            }
        }
        return normalizeSettings(DEFAULT_SETTINGS);
    });

    const [transcript, setTranscript] = useState([]);
    const [showTranscript, setShowTranscript] = useState(false);
    const transcriptEndRef = useRef(null);
    const wsRef = useRef(null);
    const micSpectrumRef = useRef(null);
    const botSpectrumRef = useRef(null);
    const [initAudio, playChunk, stopAudio, cleanupAudio, getPlaybackDelay] = useAudio();
    // Bot text waiting for the audio before it to finish playing; cancelled on interruption.
    const pendingBotTextRef = useRef([]);
    const cancelPendingBotText = () => {
        pendingBotTextRef.current.forEach(clearTimeout);
        pendingBotTextRef.current = [];
    };

    useEffect(() => {
        localStorage.setItem('settings', JSON.stringify(settings));
    }, [settings]);

    useEffect(() => {
        transcriptEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }, [transcript, showTranscript]);

    const engage = async () => {
        if (wsRef.current?.readyState === WebSocket.OPEN) {
            wsRef.current.close();
        }

        cancelPendingBotText();
        setTranscript([]);
        console.log('Connecting ', apiUrl)
        const params = new URLSearchParams({
            pipeline: settings.pipeline,
            language: settings.language
        });
        if (settings.voice) {
            params.set('voice', settings.voice);
        }

        // The ID token goes in the Sec-WebSocket-Protocol header (as `auth.<token>`), not the
        // URL, so it never shows up in access logs. The server echoes back only `voicebot`.
        const token = (await fetchAuthSession()).tokens.idToken.toString();
        const protocols = ['voicebot', `auth.${token}`];

        const ws = new WebSocket(`${apiUrl}?${params.toString()}`, protocols);
        // Audio arrives as binary PCM16 frames; control events arrive as JSON text.
        ws.binaryType = 'arraybuffer';
        wsRef.current = ws;

        ws.onopen = async () => {
            try {
                const { micAnalyser, botAnalyser, sampleRate } = await initAudio(onAudioCapture);
                micSpectrumRef.current?.setAnalyser(micAnalyser, sampleRate);
                botSpectrumRef.current?.setAnalyser(botAnalyser, sampleRate);
            } catch (error) {
                console.error('Error initializing audio:', error);
                alert('Could not access the microphone. Check the browser permission and try again.');
                ws.close();
            }
        };

        ws.onmessage = (event) => {
            if (event.data instanceof ArrayBuffer) {
                const float32Array = pcm16ToFloat(event.data);
                if (float32Array.length > 0) {
                    playChunk(float32Array);
                }
                return;
            }

            let message;
            try {
                message = JSON.parse(event.data);
            } catch (error) {
                console.error('Unexpected WebSocket message:', error);
                return;
            }
            console.log(message);

            if (message.event === 'stop' || message.event === 'interruption') {
                stopAudio();
                cancelPendingBotText();
            }

            if (message.event === 'user_transcript' || message.event === 'bot_transcript') {
                const role = message.event === 'user_transcript' ? 'user' : 'bot';
                const addEntry = () => setTranscript(prev => {
                    const last = prev[prev.length - 1];
                    // Consecutive bot sentences belong to the same reply.
                    if (role === 'bot' && last?.role === 'bot') {
                        return [...prev.slice(0, -1), { role, text: `${last.text} ${message.data}` }];
                    }
                    return [...prev, { role, text: message.data }];
                });
                if (role === 'bot') {
                    // Show the text when the audio received before it has finished playing.
                    pendingBotTextRef.current.push(setTimeout(addEntry, getPlaybackDelay() * 1000));
                } else {
                    addEntry();
                }
            }
        };

        ws.onerror = (error) => {
            console.error('WebSocket error:', error);
        };

        ws.onclose = (event) => {
            console.log('WebSocket closed:', event);
            // 4000-4999 are application close codes from the backend, e.g. a pipeline that
            // isn't configured or a session timeout.
            if (event.code >= 4000 && event.code < 5000 && event.reason) {
                alert(event.reason);
            }
            setEngaged(false);
        };
    };

    const onAudioCapture = (pcm16Buffer) => {
        if (wsRef.current?.readyState === WebSocket.OPEN) {
            wsRef.current.send(pcm16Buffer);
        }
    };

    const disengage = () => {
        cancelPendingBotText();
        if (wsRef.current?.readyState === WebSocket.OPEN) {
            wsRef.current.close();
        }

        cleanupAudio();

        if (micSpectrumRef.current) {
            micSpectrumRef.current.reset();
            micSpectrumRef.current.cleanup();
        }
        if (botSpectrumRef.current) {
            botSpectrumRef.current.reset();
            botSpectrumRef.current.cleanup();
        }
    };

    useEffect(() => {
        isEngaged ? engage() : disengage();
        return disengage;
    }, [isEngaged]);

    return (
        <div className="app">
            <Navbar
                className='header'
                bg='light'
                expand='lg'
                style={{
                    transition: 'opacity 0.3s ease',
                    display: headerVisible ? 'flex' : 'none',
                    pointerEvents: headerVisible ? 'auto' : 'none'
                }}
            >
                <Navbar.Brand className='px-4'>Employee support voicebot</Navbar.Brand>
                {
                    <Nav className='d-flex flex-row p-2 nav-strip flex-grow-1 justify-content-end'>
                        <Nav.Link onClick={() => {
                            setEngaged(!isEngaged)
                        }}>
                            {isEngaged ? 'Disengage' : 'Engage'}
                        </Nav.Link>

                        <Nav.Link onClick={() => setShowTranscript(!showTranscript)} active={showTranscript}>
                            Transcript
                        </Nav.Link>

                        <Nav.Link
                            onClick={isEngaged ? undefined : () => setShowSettings(true)}
                            style={{
                                opacity: isEngaged ? 0.5 : 1,
                                cursor: isEngaged ? 'not-allowed' : 'pointer'
                            }}>
                            Settings
                        </Nav.Link>

                        <Nav.Link
                            onClick={signOut}
                            style={{
                                opacity: isEngaged ? 0.5 : 1,
                                cursor: isEngaged ? 'not-allowed' : 'pointer'
                            }}>
                            Logout
                        </Nav.Link>
                    </Nav >
                }
            </Navbar >

            < div className="main-container" onClick={() => setHeaderVisible(!headerVisible)}>
                <div id="app" style={{ width: '100%', height: '100%', position: 'relative', background: 'radial-gradient(circle at center, #102010 0%, #000 70%)' }}>
                    <Spectrum ref={micSpectrumRef} color="#01ff01" />
                    <Spectrum ref={botSpectrumRef} color="#0101ff" />
                </div>
                {showTranscript && (
                    <div className="transcript-panel" onClick={(e) => e.stopPropagation()}>
                        {transcript.map((entry, i) => (
                            <div key={i} className={`transcript-entry transcript-${entry.role}`}>{entry.text}</div>
                        ))}
                        <div ref={transcriptEndRef} />
                    </div>
                )}
            </div >

            <Modal show={showSettings} onHide={() => setShowSettings(false)} centered>
                <Modal.Header closeButton>
                    <Modal.Title>Settings</Modal.Title>
                </Modal.Header>
                <Modal.Body>
                    <Form>
                        <Form.Group className="mb-3">
                            <Form.Label>Pipeline</Form.Label>
                            <Form.Select
                                value={settings.pipeline}
                                onChange={(e) => setSettings(prev => normalizeSettings({
                                    ...prev,
                                    pipeline: e.target.value
                                }))}
                            >
                                {PIPELINES.map(pipeline => (
                                    <option key={pipeline.value} value={pipeline.value}>
                                        {pipeline.label}
                                    </option>
                                ))}
                            </Form.Select>
                        </Form.Group>

                        <Form.Group className="mb-3">
                            <Form.Label>Language</Form.Label>
                            <Form.Select
                                value={settings.language}
                                onChange={(e) => setSettings(prev => normalizeSettings({
                                    ...prev,
                                    language: e.target.value
                                }))}
                            >
                                {getPipeline(settings.pipeline).languages.map(language => (
                                    <option key={language.value} value={language.value}>
                                        {language.label}
                                    </option>
                                ))}
                            </Form.Select>
                        </Form.Group>

                        {getVoices(settings.pipeline, settings.language).length > 0 && (
                            <Form.Group className="mb-3">
                                <Form.Label>Voice</Form.Label>
                                <Form.Select
                                    value={settings.voice ?? ''}
                                    onChange={(e) => setSettings(prev => normalizeSettings({
                                        ...prev,
                                        voice: e.target.value
                                    }))}
                                >
                                    {getVoices(settings.pipeline, settings.language).map(voice => (
                                        <option key={voice.value} value={voice.value}>
                                            {voice.label}
                                        </option>
                                    ))}
                                </Form.Select>
                            </Form.Group>
                        )}
                    </Form>
                </Modal.Body>
            </Modal>
        </div >
    );
}

export default Content;
