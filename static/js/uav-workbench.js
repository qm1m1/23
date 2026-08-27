(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const csrf = $('csrfToken').value;
  const state = {
    view: 'rtmp',
    imageFile: null,
    videoFile: null,
    camera: { stream: null, ws: null, running: false, raf: 0, lastSent: 0, subtitleTimer: 0 },
    rtmp: {
      ws: null, player: null, pendingUrl: '', running: false, subtitleTimer: 0,
      offsetMs: 0, rttMs: null, pingTimer: 0, overlayRaf: 0,
      captureRaf: 0, captureCanvas: null, lastCaptureAt: 0, frameSeq: 0,
      overlayFrom: [], overlayTarget: [], overlayOcr: [], overlayStart: 0,
      overlayDuration: 120, lastOverlayResultAt: 0, failureTimer: 0,
      automatic: false, autoQueue: [], attemptFailed: false, confirmed: false,
    },
    history: { source: '', query: '', offset: 0, limit: 20, total: 0, records: [], selected: null },
    flight: { telemetry: null, device: null },
  };

  const viewCopy = {
    image: ['图片识别', ''],
    video: ['视频识别', ''],
    camera: ['实时识别', ''],
    rtmp: ['无人机直播', ''],
    history: ['历史记录', ''],
  };

  function escapeHtml(value) {
    const node = document.createElement('div');
    node.textContent = value == null ? '' : String(value);
    return node.innerHTML;
  }

  async function jsonFetch(url, options = {}) {
    const headers = new Headers(options.headers || {});
    if (!['GET', 'HEAD'].includes((options.method || 'GET').toUpperCase())) headers.set('X-CSRFToken', csrf);
    const response = await fetch(url, { ...options, headers });
    let data;
    try { data = await response.json(); } catch (_) { data = {}; }
    if (!response.ok) throw new Error(data.detail || data.error || `请求失败（${response.status}）`);
    return data;
  }

  function toast(message, kind = '') {
    const item = document.createElement('div');
    item.className = `toast ${kind}`;
    item.textContent = message;
    $('toastStack').appendChild(item);
    setTimeout(() => item.remove(), 3600);
  }

  function switchView(view) {
    if (!viewCopy[view]) return;
    state.view = view;
    document.querySelectorAll('[data-view]').forEach((el) => el.classList.toggle('active', el.dataset.view === view));
    document.querySelectorAll('[data-view-link]').forEach((el) => el.classList.toggle('active', el.dataset.viewLink === view));
    [$('pageTitle').textContent, $('pageDescription').textContent] = viewCopy[view];
    history.replaceState(null, '', `#${view}`);
    if (view === 'history') loadHistory();
    $('moreMenu').classList.add('hidden');
    $('moreTrigger').setAttribute('aria-expanded', 'false');
  }

  document.querySelectorAll('[data-view-link]').forEach((el) => el.addEventListener('click', (event) => {
    event.preventDefault();
    switchView(el.dataset.viewLink);
  }));
  $('moreTrigger').addEventListener('click', (event) => {
    event.stopPropagation();
    const opening = $('moreMenu').classList.contains('hidden');
    $('moreMenu').classList.toggle('hidden', !opening);
    $('moreTrigger').setAttribute('aria-expanded', String(opening));
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('.more-nav')) {
      $('moreMenu').classList.add('hidden');
      $('moreTrigger').setAttribute('aria-expanded', 'false');
    }
  });
  switchView(location.hash.slice(1) || 'rtmp');

  let deviceStatusSocket = null;
  let deviceStatusRetry = null;
  function finiteNumber(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function formatMetric(value, digits = 0, suffix = '') {
    const number = finiteNumber(value);
    return number == null ? '--' : `${number.toFixed(digits)}${suffix}`;
  }

  function formatCoordinate(value, positive, negative) {
    const number = finiteNumber(value);
    if (number == null) return '--';
    return `${Math.abs(number).toFixed(6)}° ${number >= 0 ? positive : negative}`;
  }

  function telemetryAgeLabel(telemetry) {
    const received = finiteNumber(telemetry?.received_epoch_ms);
    if (received == null) return '等待遥测';
    const seconds = Math.max(0, Math.round((Date.now() - received) / 1000));
    if (seconds <= 1) return '实时';
    if (seconds < 60) return `${seconds} 秒前`;
    return `${Math.floor(seconds / 60)} 分钟前`;
  }

  function updateCompass(heading) {
    const needle = $('flightCompassNeedle');
    if (!needle) return;
    const value = finiteNumber(heading);
    needle.style.transform = `rotate(${value == null ? 0 : value}deg)`;
  }

  function renderFlightTelemetry(device = null) {
    if (!$('flightTelemetryState')) return;
    state.flight.device = device;
    state.flight.telemetry = device?.telemetry || null;
    const telemetry = state.flight.telemetry;
    const online = Boolean(device?.online);
    const hasTelemetry = Boolean(telemetry);
    $('flightTelemetryPanel')?.classList.toggle('offline', !online || !hasTelemetry);
    $('flightTelemetryState').textContent = hasTelemetry ? telemetryAgeLabel(telemetry) : (online ? '等待 OSD' : '未连接');
    $('flightCallsign').textContent = device?.name || 'DJI Pilot 2';
    $('flightDeviceMeta').textContent = [device?.controller_model, device?.gateway_sn, device?.ip].filter(Boolean).join(' · ') || 'Cloud API';
    $('flightLat').textContent = formatCoordinate(telemetry?.latitude, 'N', 'S');
    $('flightLon').textContent = formatCoordinate(telemetry?.longitude, 'E', 'W');
    $('flightAltRel').textContent = formatMetric(telemetry?.relative_altitude_m, 1, ' m');
    $('flightAltAsl').textContent = formatMetric(telemetry?.altitude_asl_m, 1, ' m');
    $('flightSpeed').textContent = formatMetric(telemetry?.speed_mps, 1, ' m/s');
    $('flightHeading').textContent = formatMetric(telemetry?.heading_deg, 0, '°');
    $('flightSatellites').textContent = formatMetric(telemetry?.satellites, 0);
    $('flightBattery').textContent = formatMetric(telemetry?.battery_percent, 0, '%');
    const battery = finiteNumber(telemetry?.battery_percent);
    if ($('flightBatteryBar')) $('flightBatteryBar').style.width = `${Math.min(100, Math.max(0, battery ?? 0))}%`;
    $('flightMode').textContent = telemetry?.flight_mode || '--';
    $('flightFreshness').textContent = hasTelemetry ? telemetryAgeLabel(telemetry) : '等待 Pilot 2 上报位置';
    updateCompass(telemetry?.heading_deg);
  }

  function renderDeviceStatus(devices) {
    const online = (devices || []).filter((device) => device.online);
    const health = $('deviceHealth');
    health.classList.toggle('online', online.length > 0);
    health.classList.toggle('offline', online.length === 0);
    if (!online.length) {
      health.querySelector('span').textContent = '遥控器未连接';
      health.title = '等待安卓遥控器连接';
      renderFlightTelemetry(null);
      return;
    }
    const device = online.find((item) => item.telemetry) || online[0];
    health.querySelector('span').textContent = online.length > 1 ? `${online.length} 台遥控器已连接` : `${device.name} 已连接`;
    const location = device.telemetry ? `${Number(device.telemetry.latitude).toFixed(6)}, ${Number(device.telemetry.longitude).toFixed(6)}` : '';
    health.title = [device.controller_model, device.ip, device.latency_ms != null ? `${device.latency_ms} ms` : '', location].filter(Boolean).join(' · ');
    renderFlightTelemetry(device);
  }
  function connectDeviceStatus() {
    clearTimeout(deviceStatusRetry);
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(`${protocol}//${location.host}/ws/device/status/`);
    deviceStatusSocket = socket;
    socket.onmessage = (message) => {
      try {
        const event = JSON.parse(message.data);
        if (event.type === 'device_status') renderDeviceStatus(event.devices);
      } catch (_) {}
    };
    socket.onclose = () => {
      if (deviceStatusSocket !== socket) return;
      renderDeviceStatus([]);
      deviceStatusRetry = setTimeout(connectDeviceStatus, 2500);
    };
    socket.onerror = () => socket.close();
  }
  connectDeviceStatus();

  $('bindingCode')?.addEventListener('click', async () => {
    const code = $('bindingCode').dataset.code || '';
    try {
      await navigator.clipboard.writeText(code);
      toast(`绑定码 ${code} 已复制`, 'success');
    } catch (_) {
      toast(`工作站绑定码：${code}`, 'success');
    }
  });

  async function connectHotspotNow(credentials = null) {
    const button = $('connectHotspot');
    button.classList.add('connecting');
    try {
      const data = await jsonFetch('/recognition/api/device/hotspot/', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(credentials || {}),
      });
      toast(data.message || `正在连接 ${data.ssid}`, 'success');
      closeDrawers();
    } catch (error) {
      if (!credentials) {
        try { const status = await jsonFetch('/recognition/api/device/hotspot/'); $('hotspotSsid').value = status.ssid || 'DJI RC Pro Enterprise'; } catch (_) {}
        $('hotspotStatus').querySelector('strong').textContent = '需要热点凭据';
        $('hotspotStatus').querySelector('small').textContent = error.message;
        openDrawer($('hotspotDrawer'));
      } else toast(error.message, 'error');
    } finally { button.classList.remove('connecting'); }
  }
  $('connectHotspot').addEventListener('click', () => connectHotspotNow());
  $('saveAndConnectHotspot').addEventListener('click', () => {
    const ssid = $('hotspotSsid').value.trim();
    const password = $('hotspotPassword').value;
    if (!ssid || password.length < 8) { toast('请填写热点名称和至少 8 位密码', 'error'); return; }
    connectHotspotNow({ ssid, password });
  });
  async function refreshComputerIp() {
    try {
      const data = await jsonFetch('/recognition/api/device/network/');
      const address = data.primary_ip ? `${data.primary_ip}:${data.port}` : '未检测到局域网';
      $('computerIp').textContent = data.primary_ip ? '接收端网络：已就绪' : '接收端网络：未就绪';
      $('computerIp').dataset.address = address;
      $('computerIp').dataset.rtmpUrl = data.stream_url || data.rtmp_url || '';
      $('computerIp').dataset.pilotPushUrl = data.pilot_push_url || data.rtmp_url || '';
      $('pilotPushAddress').textContent = $('computerIp').dataset.pilotPushUrl || '暂未生成，请先连接遥控器热点';
      $('computerIp').title = (data.ips || []).length > 1 ? `工程信息：${data.ips.join('、')}` : '接收端网络正常';
    } catch (_) {
      $('computerIp').textContent = '接收端网络：检测失败';
      $('computerIp').dataset.rtmpUrl = '';
      $('computerIp').dataset.pilotPushUrl = '';
      $('pilotPushAddress').textContent = '暂未生成，请先连接遥控器热点';
    }
  }
  $('copyPilotPushAddress').addEventListener('click', async () => {
    const url = $('computerIp').dataset.pilotPushUrl;
    if (!url) return toast('地址尚未生成，请确认已经连接遥控器热点', 'error');
    try {
      await navigator.clipboard.writeText(url);
      toast('推流地址已复制，粘贴到 DJI Pilot 2 即可', 'success');
    } catch (_) {
      $('rtmpUrl').value = url;
      toast('系统无法自动复制，地址已放入下方输入框', 'error');
    }
  });
  refreshComputerIp();
  setInterval(refreshComputerIp, 5000);

  function formatBytes(bytes) {
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }

  function setStatus(id, text, kind = 'neutral') {
    const el = $(id);
    el.textContent = text;
    el.className = `status-badge ${kind}`;
  }

  function renderObjects(containerId, countId, objects) {
    const container = $(containerId);
    const groups = new Map();
    (objects || []).forEach((object) => {
      const type = object.type || String(object);
      const current = groups.get(type) || { count: 0, score: 0 };
      current.count += 1;
      current.score = Math.max(current.score, Number(object.score || 0));
      groups.set(type, current);
    });
    if (countId) $(countId).textContent = String((objects || []).length);
    if (!groups.size) {
      container.className = 'object-list empty-copy';
      container.textContent = '未检测到目标';
      return;
    }
    container.className = 'object-list';
    container.innerHTML = [...groups.entries()].map(([name, item]) =>
      `<div class="object-row"><span>${escapeHtml(name)}${item.count > 1 ? ` × ${item.count}` : ''}</span><b>${item.score ? `${(item.score * 100).toFixed(0)}%` : '已识别'}</b></div>`
    ).join('');
  }

  function wireDrop(input, drop, onFile) {
    input.addEventListener('change', () => input.files[0] && onFile(input.files[0]));
    ['dragenter', 'dragover'].forEach((name) => drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.add('dragover'); }));
    ['dragleave', 'drop'].forEach((name) => drop.addEventListener(name, (event) => { event.preventDefault(); drop.classList.remove('dragover'); }));
    drop.addEventListener('drop', (event) => event.dataTransfer.files[0] && onFile(event.dataTransfer.files[0]));
  }

  function selectImage(file) {
    if (!file.type.startsWith('image/')) return toast('请选择图片文件', 'error');
    state.imageFile = file;
    $('imagePreview').src = URL.createObjectURL(file);
    $('imageStage').classList.add('has-media');
    $('imageFileMeta').textContent = `${file.name} · ${formatBytes(file.size)}`;
    $('imageRun').disabled = false;
    $('imageReset').classList.remove('hidden');
    setStatus('imageStatus', '待分析');
  }

  wireDrop($('imageInput'), $('imageDrop'), selectImage);
  $('imageReset').addEventListener('click', () => {
    state.imageFile = null;
    $('imageInput').value = '';
    $('imageStage').classList.remove('has-media');
    $('imagePreview').removeAttribute('src');
    $('imageRun').disabled = true;
    $('imageReset').classList.add('hidden');
    $('imageFileMeta').textContent = '尚未选择文件';
  });

  $('imageRun').addEventListener('click', async () => {
    if (!state.imageFile) return;
    const form = new FormData();
    form.append('image', state.imageFile);
    $('imageLoading').classList.remove('hidden');
    $('imageRun').disabled = true;
    setStatus('imageStatus', '分析中', 'active');
    try {
      const data = await jsonFetch('/recognition/api/recognize/', { method: 'POST', body: form });
      $('imagePreview').src = `data:image/jpeg;base64,${data.annotated_image}`;
      renderObjects('imageObjects', 'imageObjectCount', data.objects);
      $('imageOcr').textContent = data.ocr_content || '未识别到文字';
      $('imageOcr').classList.toggle('muted', !data.ocr_content);
      $('imageSummary').textContent = data.conclusion || '未生成场景结论';
      $('imageSummary').classList.toggle('muted', !data.conclusion);
      setStatus('imageStatus', '已完成', 'done');
      toast('图片分析完成', 'success');
    } catch (error) {
      setStatus('imageStatus', '失败', 'error');
      toast(error.message, 'error');
    } finally {
      $('imageLoading').classList.add('hidden');
      $('imageRun').disabled = false;
    }
  });

  function selectVideo(file) {
    if (!file.type.startsWith('video/') && !/\.(mp4|mov|avi|mkv)$/i.test(file.name)) return toast('请选择视频文件', 'error');
    state.videoFile = file;
    $('videoStage').classList.add('has-media');
    $('videoFrame').src = '';
    $('videoFileMeta').textContent = `${file.name} · ${formatBytes(file.size)}`;
    $('videoRun').disabled = false;
    $('videoReset').classList.remove('hidden');
  }
  wireDrop($('videoInput'), $('videoDrop'), selectVideo);
  $('videoReset').addEventListener('click', () => {
    state.videoFile = null;
    $('videoInput').value = '';
    $('videoStage').classList.remove('has-media');
    $('videoFrame').removeAttribute('src');
    $('videoRun').disabled = true;
    $('videoReset').classList.add('hidden');
    $('videoFileMeta').textContent = '上传后按关键帧持续分析';
  });

  function handleVideoEvent(event) {
    if (event.type === 'loading' || event.type === 'ready') {
      $('videoLoadingText').textContent = event.message || (event.type === 'ready' ? '模型已就绪' : '正在加载模型');
    } else if (event.type === 'frame') {
      renderObjects('videoObjects', 'videoObjectCount', event.objects);
    } else if (event.type === 'keyframe') {
      if (event.annotated_b64) $('videoFrame').src = `data:image/jpeg;base64,${event.annotated_b64}`;
      renderObjects('videoObjects', 'videoObjectCount', event.objects);
      if (event.ocr_content) {
        $('videoOcr').textContent = event.ocr_content;
        $('videoOcr').classList.remove('muted');
      }
    } else if (event.type === 'llm') {
      $('videoSummary').textContent = event.summary || '未生成总结';
      $('videoSummary').classList.remove('muted');
    } else if (event.type === 'progress') {
      const pct = Math.min(100, Number(event.pct || 0));
      $('videoProgress').style.width = `${pct}%`;
      $('videoProgressText').textContent = `${pct.toFixed(0)}%`;
      $('videoLoadingSub').textContent = `${event.speed || 0} 帧/秒 · ${event.key_frames || 0} 个关键帧`;
    } else if (event.type === 'done') {
      $('videoProgress').style.width = '100%';
      $('videoProgressText').textContent = '100%';
      $('videoLoading').classList.add('hidden');
      $('videoRun').disabled = false;
      setStatus('videoStatus', '已完成', 'done');
      toast(`视频分析完成，共提取 ${event.key_frames_count || 0} 个关键帧`, 'success');
    } else if (event.type === 'error') {
      throw new Error(event.message || '视频分析失败');
    }
  }

  $('videoRun').addEventListener('click', async () => {
    if (!state.videoFile) return;
    const form = new FormData();
    form.append('video', state.videoFile);
    $('videoLoading').classList.remove('hidden');
    $('videoProgressRow').classList.remove('hidden');
    $('videoRun').disabled = true;
    setStatus('videoStatus', '处理中', 'active');
    try {
      const response = await fetch('/recognition/api/video/stream/', { method: 'POST', headers: { 'X-CSRFToken': csrf }, body: form });
      if (!response.ok) throw new Error(`视频上传失败（${response.status}）`);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split('\n\n');
        buffer = events.pop();
        for (const block of events) {
          const line = block.split('\n').find((item) => item.startsWith('data: '));
          if (line) handleVideoEvent(JSON.parse(line.slice(6)));
        }
      }
    } catch (error) {
      $('videoLoading').classList.add('hidden');
      $('videoRun').disabled = false;
      setStatus('videoStatus', '失败', 'error');
      toast(error.message, 'error');
    }
  });

  const settingsTemplate = (prefix) => `
    <label>检测频率（FPS）<input id="${prefix}YoloFps" type="number" min="0" max="30" step="1" value="8"></label>
    <label>置信度（%）<input id="${prefix}Conf" type="number" min="5" max="95" step="5" value="25"></label>
    <label>OCR 间隔（秒）<input id="${prefix}OcrInterval" type="number" min="0.2" max="10" step="0.1" value="0.5"></label>
    <label>总结间隔（秒）<input id="${prefix}LlmInterval" type="number" min="5" max="120" step="5" value="15"></label>
    <label style="grid-column:1/-1">关注类别<input id="${prefix}Classes" type="text" placeholder="留空识别全部；多个类别用逗号分隔"></label>
    <div class="switch-row">
      <label><input id="${prefix}EnableYolo" type="checkbox" checked data-switch="enable_yolo">目标检测</label>
      <label><input id="${prefix}EnableOcr" type="checkbox" checked data-switch="enable_ocr">文字识别</label>
      <label><input id="${prefix}EnableLlm" type="checkbox" checked data-switch="enable_llm">语义总结</label>
      <label><input id="${prefix}EnableTracking" type="checkbox" checked data-switch="enable_tracking">目标跟踪</label>
      <label><input id="${prefix}EnablePlate" type="checkbox" checked data-switch="enable_plate">车牌识别</label>
    </div>`;
  $('cameraSettings').innerHTML = settingsTemplate('camera');
  $('rtmpSettings').innerHTML = settingsTemplate('rtmp');

  const inspectorTemplate = (prefix) => `
    <div class="inspector-head"><strong>实时结果</strong><span class="status-badge neutral" id="${prefix}Status">未连接</span></div>
    <section class="result-section"><h2>场景结论</h2><p class="result-copy muted" id="${prefix}Summary">语义总结将在识别过程中更新。</p></section>
    <section class="result-section"><h2>当前目标 <span id="${prefix}ObjectCount">0</span></h2><div class="object-list empty-copy" id="${prefix}Objects">尚无目标</div></section>
    <section class="result-section"><h2>识别文字</h2><p class="ocr-copy muted" id="${prefix}Ocr">尚无文字</p></section>`;
  const flightTelemetryTemplate = `
    <div class="flight-telemetry" id="flightTelemetryPanel">
      <div class="flight-head">
        <span><small>Flight Telemetry</small><b id="flightCallsign">DJI Pilot 2</b><i id="flightDeviceMeta">Cloud API</i></span>
        <em id="flightTelemetryState">未连接</em>
      </div>
      <div class="flight-hud">
        <div class="compass-ring"><span>N</span><i id="flightCompassNeedle"></i><b id="flightHeading">--</b></div>
        <div class="hud-metrics">
          <span><small>ALT</small><strong id="flightAltRel">--</strong></span>
          <span><small>SPD</small><strong id="flightSpeed">--</strong></span>
        </div>
      </div>
      <div class="coord-strip">
        <span><small>LAT</small><b id="flightLat">--</b></span>
        <span><small>LON</small><b id="flightLon">--</b></span>
      </div>
      <div class="flight-meta-grid">
        <span><small>ASL</small><b id="flightAltAsl">--</b></span>
        <span><small>SAT</small><b id="flightSatellites">--</b></span>
        <span class="battery-cell"><small>BAT</small><b id="flightBattery">--</b><i><em id="flightBatteryBar"></em></i></span>
        <span><small>MODE</small><b id="flightMode">--</b></span>
      </div>
      <div class="flight-footer"><span id="flightFreshness">等待 Pilot 2 上报位置</span></div>
    </div>`;
  $('cameraInspector').innerHTML = inspectorTemplate('camera');
  $('rtmpInspector').innerHTML = flightTelemetryTemplate + inspectorTemplate('rtmp');
  renderFlightTelemetry(null);

  document.querySelectorAll('[data-settings-toggle]').forEach((button) => button.addEventListener('click', () => {
    $(`${button.dataset.settingsToggle}Settings`).classList.toggle('hidden');
  }));

  function liveOptions(prefix) {
    return {
      device: '0',
      conf: Number($(`${prefix}Conf`).value) / 100,
      yolo_fps: Number($(`${prefix}YoloFps`).value),
      ocr_interval: Number($(`${prefix}OcrInterval`).value),
      llm_interval: Number($(`${prefix}LlmInterval`).value),
      classes: $(`${prefix}Classes`).value.trim(),
      enable_yolo: $(`${prefix}EnableYolo`).checked,
      enable_ocr: $(`${prefix}EnableOcr`).checked,
      enable_llm: $(`${prefix}EnableLlm`).checked,
      enable_tracking: $(`${prefix}EnableTracking`).checked,
      enable_plate: $(`${prefix}EnablePlate`).checked,
    };
  }

  ['camera', 'rtmp'].forEach((prefix) => {
    $(`${prefix}Settings`).querySelectorAll('[data-switch]').forEach((input) => input.addEventListener('change', () => {
      const ws = state[prefix].ws;
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'switch', [input.dataset.switch]: input.checked }));
    }));
  });

  function showSubtitle(prefix, text) {
    const el = $(`${prefix}Subtitle`);
    if (!text || text === el.dataset.value) return;
    el.dataset.value = text;
    el.textContent = text.replace(/\s+/g, ' ').trim().slice(0, 180);
    el.classList.remove('hidden');
    clearTimeout(state[prefix].subtitleTimer);
    state[prefix].subtitleTimer = setTimeout(() => el.classList.add('hidden'), 5200);
  }

  function prepareCanvas(video, canvas, width, height) {
    canvas.width = width || video.videoWidth || 960;
    canvas.height = height || video.videoHeight || 540;
  }

  function drawOverlay(canvas, objects, ocrTexts) {
    const context = canvas.getContext('2d');
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.lineWidth = Math.max(2, canvas.width / 480);
    context.font = `600 ${Math.max(12, canvas.width / 60)}px sans-serif`;
    (objects || []).forEach((object) => {
      if (!object.boxes || object.boxes.length < 4) return;
      const [x1, y1, x2, y2] = object.boxes;
      context.strokeStyle = '#55e6ad';
      context.strokeRect(x1, y1, x2 - x1, y2 - y1);
      const label = `${object.type || '目标'} ${Math.round(Number(object.score || 0) * 100)}%`;
      const labelWidth = context.measureText(label).width + 10;
      context.fillStyle = 'rgba(8,70,52,.9)';
      context.fillRect(x1, Math.max(0, y1 - 24), labelWidth, 23);
      context.fillStyle = '#fff';
      context.fillText(label, x1 + 5, Math.max(17, y1 - 7));
    });
    context.strokeStyle = '#44b8ff';
    (ocrTexts || []).forEach((item) => {
      if (!item.boxes || item.boxes.length < 4) return;
      context.beginPath();
      item.boxes.forEach((point, index) => index ? context.lineTo(point[0], point[1]) : context.moveTo(point[0], point[1]));
      context.closePath();
      context.stroke();
    });
  }

  function overlayKey(object, index) {
    return object.track_id != null ? `track:${object.track_id}` : `${object.type || 'object'}:${index}`;
  }

  function currentRtmpObjects(now = performance.now()) {
    const rtmp = state.rtmp;
    const progress = Math.min(1, Math.max(0, (now - rtmp.overlayStart) / Math.max(1, rtmp.overlayDuration)));
    const eased = 1 - Math.pow(1 - progress, 3);
    const fromMap = new Map(rtmp.overlayFrom.map((object, index) => [overlayKey(object, index), object]));
    return rtmp.overlayTarget.map((target, index) => {
      const from = fromMap.get(overlayKey(target, index)) || target;
      if (!from.boxes || !target.boxes) return target;
      return {
        ...target,
        boxes: target.boxes.map((value, boxIndex) => Number(from.boxes[boxIndex] ?? value) + (Number(value) - Number(from.boxes[boxIndex] ?? value)) * eased),
      };
    });
  }

  function renderRtmpOverlay(now) {
    if (!state.rtmp.running) return;
    drawOverlay($('rtmpOverlay'), currentRtmpObjects(now), state.rtmp.overlayOcr);
    state.rtmp.overlayRaf = requestAnimationFrame(renderRtmpOverlay);
  }

  function scheduleRtmpOverlay(event) {
    const now = performance.now();
    const elapsed = state.rtmp.lastOverlayResultAt ? now - state.rtmp.lastOverlayResultAt : 120;
    state.rtmp.overlayFrom = currentRtmpObjects(now);
    state.rtmp.overlayTarget = (event.objects || []).map((object) => ({ ...object, boxes: object.boxes ? [...object.boxes] : object.boxes }));
    state.rtmp.overlayOcr = event.ocr_texts || [];
    state.rtmp.overlayStart = now;
    state.rtmp.overlayDuration = Math.min(260, Math.max(70, elapsed * .9));
    state.rtmp.lastOverlayResultAt = now;
    const timing = event.timing || {};
    if (timing.frame_width && timing.frame_height) {
      const canvas = $('rtmpOverlay');
      if (canvas.width !== timing.frame_width || canvas.height !== timing.frame_height) {
        canvas.width = timing.frame_width;
        canvas.height = timing.frame_height;
      }
    }
  }

  function handleLiveEvent(prefix, event) {
    if (['connected', 'loading', 'ready', 'started', 'stream_ready'].includes(event.type)) {
      $(`${prefix}Connection`).textContent = event.message || '识别服务已连接';
      if (event.type === 'started') setStatus(`${prefix}Status`, prefix === 'rtmp' ? '加载模型' : '识别中', 'active');
      if (prefix === 'rtmp' && (event.type === 'ready' || event.type === 'stream_ready')) {
        if (event.type === 'stream_ready') setStatus('rtmpStatus', '识别中', 'active');
        startRtmpPlayback(state.rtmp.pendingUrl);
      }
      return;
    }
    if (event.type === 'error') {
      setStatus(`${prefix}Status`, '异常', 'error');
      toast(event.message || '实时识别发生错误', 'error');
      return;
    }
    if (event.type === 'result') {
      if (prefix === 'rtmp' && !state.rtmp.player) startRtmpPlayback(state.rtmp.pendingUrl);
      renderObjects(`${prefix}Objects`, `${prefix}ObjectCount`, event.objects || []);
      if (prefix === 'rtmp') scheduleRtmpOverlay(event);
      else drawOverlay($(`${prefix}Overlay`), event.objects, event.ocr_texts);
      if (event.ocr_content) {
        showSubtitle(prefix, event.ocr_content);
        $(`${prefix}Ocr`).textContent = event.ocr_content;
        $(`${prefix}Ocr`).classList.remove('muted');
      }
      if (prefix === 'camera') $('cameraLatency').textContent = event.timing?.server_pipeline_ms ? `${Math.round(event.timing.server_pipeline_ms)} ms` : `${Math.round(1000 / Math.max(1, event.fps || 1))} ms`;
      if (prefix === 'rtmp') updateRtmpLatency(event.timing || {});
      return;
    }
    if (event.type === 'llm') {
      $(`${prefix}Summary`).textContent = event.summary || '未生成总结';
      $(`${prefix}Summary`).classList.remove('muted');
    }
  }

  async function acquireCamera() {
    const attempts = [
      { video: { facingMode: 'environment', width: { ideal: 960 }, height: { ideal: 540 } }, audio: false },
      { video: { width: { ideal: 960 }, height: { ideal: 540 } }, audio: false },
      { video: true, audio: false },
    ];
    let lastError;
    for (const constraints of attempts) {
      try { return await navigator.mediaDevices.getUserMedia(constraints); } catch (error) { lastError = error; }
    }
    throw lastError;
  }

  function stopCamera() {
    const camera = state.camera;
    camera.running = false;
    cancelAnimationFrame(camera.raf);
    if (camera.ws) {
      try { camera.ws.send(JSON.stringify({ type: 'stop' })); camera.ws.close(); } catch (_) {}
      camera.ws = null;
    }
    if (camera.stream) camera.stream.getTracks().forEach((track) => track.stop());
    camera.stream = null;
    $('cameraVideo').srcObject = null;
    $('cameraPlaceholder').classList.remove('hidden');
    $('cameraLive').classList.add('hidden');
    $('cameraStart').classList.remove('hidden');
    $('cameraStop').classList.add('hidden');
    $('cameraSummarize').disabled = true;
    $('cameraConnection').textContent = '设备未连接';
    setStatus('cameraStatus', '未连接');
    $('cameraOverlay').getContext('2d').clearRect(0, 0, $('cameraOverlay').width, $('cameraOverlay').height);
  }

  $('cameraStart').addEventListener('click', async () => {
    if (!navigator.mediaDevices?.getUserMedia) return toast('浏览器不支持摄像头，或当前地址不是安全环境', 'error');
    try {
      const stream = await acquireCamera();
      const video = $('cameraVideo');
      state.camera.stream = stream;
      video.srcObject = stream;
      await video.play();
      const maxSide = 640;
      const scale = Math.min(1, maxSide / Math.max(video.videoWidth, video.videoHeight));
      prepareCanvas(video, $('cameraOverlay'), Math.round(video.videoWidth * scale), Math.round(video.videoHeight * scale));
      $('cameraStage').style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`;
      $('cameraPlaceholder').classList.add('hidden');
      $('cameraLive').classList.remove('hidden');
      $('cameraStart').classList.add('hidden');
      $('cameraStop').classList.remove('hidden');
      $('cameraSummarize').disabled = false;
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const ws = new WebSocket(`${protocol}//${location.host}/ws/recognition/realtime/`);
      state.camera.ws = ws;
      ws.onopen = () => ws.send(JSON.stringify({ type: 'start', ...liveOptions('camera') }));
      ws.onmessage = (message) => handleLiveEvent('camera', JSON.parse(message.data));
      ws.onerror = () => toast('相机识别通道连接失败', 'error');
      ws.onclose = () => { if (state.camera.running) stopCamera(); };
      state.camera.running = true;
      const capture = document.createElement('canvas');
      capture.width = $('cameraOverlay').width;
      capture.height = $('cameraOverlay').height;
      const captureContext = capture.getContext('2d');
      const loop = (now) => {
        if (!state.camera.running) return;
        const fps = Math.max(1, Number($('cameraYoloFps').value) || 8);
        if (now - state.camera.lastSent >= 1000 / fps && ws.readyState === WebSocket.OPEN && ws.bufferedAmount < 200000) {
          state.camera.lastSent = now;
          captureContext.drawImage(video, 0, 0, capture.width, capture.height);
          ws.send(JSON.stringify({ type: 'frame', data: capture.toDataURL('image/jpeg', .72).split(',')[1] }));
        }
        state.camera.raf = requestAnimationFrame(loop);
      };
      state.camera.raf = requestAnimationFrame(loop);
    } catch (error) {
      toast(`无法开启摄像头：${error.name || error.message}`, 'error');
      stopCamera();
    }
  });
  $('cameraStop').addEventListener('click', stopCamera);
  $('cameraSummarize').addEventListener('click', () => state.camera.ws?.send(JSON.stringify({ type: 'llm_now' })));

  function updateRtmpLatency(timing) {
    const serverNow = Date.now() + state.rtmp.offsetMs;
    if (timing.timestamp_kind === 'browser_playback_capture' && timing.browser_capture_perf_ms != null) {
      const displayToResult = Math.max(0, performance.now() - Number(timing.browser_capture_perf_ms));
      $('rtmpLatencyLabel').textContent = '画面到结果';
      $('rtmpE2e').textContent = `${Math.round(displayToResult)} ms`;
      $('rtmpLatencyHint').textContent = '从浏览器当前显示帧截取，到检测框返回并绘制；不含摄像机到浏览器的图传延迟';
    } else if (timing.latency_scope === 'end_to_end' && timing.source_estimated_epoch_ms != null) {
      const endToEnd = Math.max(0, serverNow - Number(timing.source_estimated_epoch_ms));
      $('rtmpLatencyLabel').textContent = '端到端延迟';
      $('rtmpE2e').textContent = `${Math.round(endToEnd)} ms`;
      $('rtmpLatencyHint').textContent = '源端使用绝对 Unix PTS，数值包含编码、传输、解码、推理与结果传送';
    } else if (timing.decoded_epoch_ms != null) {
      const postIngest = Math.max(0, serverNow - Number(timing.decoded_epoch_ms));
      $('rtmpLatencyLabel').textContent = '接入后延迟';
      $('rtmpE2e').textContent = `${Math.round(postIngest)} ms`;
      $('rtmpLatencyHint').textContent = '普通 RTMP 只有相对 PTS；此值不含相机编码与推流上行，不能冒充端到端';
    }
    if (timing.processing_ms != null) $('rtmpService').textContent = `${Math.round(timing.processing_ms)} ms`;
    if (state.rtmp.rttMs != null) $('rtmpRtt').textContent = `${Math.round(state.rtmp.rttMs)} ms`;
  }

  function startRtmpCapture(video) {
    const rtmp = state.rtmp;
    if (rtmp.captureRaf) return;
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d', { alpha: false });
    rtmp.captureCanvas = canvas;
    const loop = (now) => {
      if (!rtmp.running) { rtmp.captureRaf = 0; return; }
      const fps = Math.max(1, Number($('rtmpYoloFps').value) || 8);
      const ws = rtmp.ws;
      if (video.readyState >= 2 && now - rtmp.lastCaptureAt >= 1000 / fps && ws?.readyState === WebSocket.OPEN && ws.bufferedAmount < 300000) {
        rtmp.lastCaptureAt = now;
        const scale = Math.min(1, 960 / Math.max(video.videoWidth, video.videoHeight));
        const width = Math.max(2, Math.round(video.videoWidth * scale));
        const height = Math.max(2, Math.round(video.videoHeight * scale));
        if (canvas.width !== width || canvas.height !== height) { canvas.width = width; canvas.height = height; }
        try {
          context.drawImage(video, 0, 0, width, height);
          ws.send(JSON.stringify({
            type: 'frame', frame_id: ++rtmp.frameSeq, frame_width: width, frame_height: height,
            media_time_ms: Math.round(video.currentTime * 1000), browser_capture_epoch_ms: Date.now(),
            browser_capture_perf_ms: now, data: canvas.toDataURL('image/jpeg', .7).split(',')[1],
          }));
        } catch (error) {
          cancelAnimationFrame(rtmp.captureRaf);
          rtmp.captureRaf = 0;
          $('rtmpConnection').textContent = '视频已播放，但浏览器无法读取当前画面帧';
          toast(`画面截帧失败：${error.message || error}`, 'error');
          return;
        }
      }
      rtmp.captureRaf = requestAnimationFrame(loop);
    };
    rtmp.captureRaf = requestAnimationFrame(loop);
  }

  const streamUrlStorageKey = 'uav-insight.last-working-stream-url';

  function normalizeStreamUrl(rawValue) {
    let value = String(rawValue || '').trim();
    if (!value) return '';
    if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(value)) value = `rtmp://${value}`;
    if (!/^(rtmps?|rtsps?):\/\//i.test(value)) return '';
    try {
      const parsed = new URL(value);
      if (!parsed.hostname) return '';
      if (/^rtmps?:$/i.test(parsed.protocol)) {
        if (!parsed.port) parsed.port = parsed.protocol.toLowerCase() === 'rtmps:' ? '1936' : '1935';
        if (!parsed.pathname || parsed.pathname === '/') parsed.pathname = '/live/drone';
      }
      return parsed.toString().replace(/\/$/, '');
    } catch (_) {
      return '';
    }
  }

  function setManualStreamVisible(visible, reason = '') {
    $('rtmpManualPanel').classList.toggle('hidden', !visible);
    $('rtmpManualToggle').classList.toggle('hidden', visible || state.rtmp.running);
    if (reason) $('rtmpAutoHint').textContent = reason;
    if (visible) {
      const suggested = $('computerIp').dataset.pilotPushUrl || '';
      $('pilotPushAddress').textContent = suggested || '暂未生成，请先连接遥控器热点';
      if (!$('rtmpUrl').value && suggested) $('rtmpUrl').placeholder = suggested;
    }
  }

  function rememberWorkingStream(url) {
    try { localStorage.setItem(streamUrlStorageKey, url); } catch (_) {}
  }

  async function requestPilotLive(action, streamUrl = '') {
    const body = { action };
    if (streamUrl) body.stream_url = streamUrl;
    const data = await jsonFetch('/recognition/api/dji-cloud/live/', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    return data;
  }

  async function getPilotCloudStatus() {
    return jsonFetch('/recognition/api/dji-cloud/status/');
  }

  function pilotStatusShowsJsBridgeStreaming(status) {
    const diagnostics = Array.isArray(status?.pilot_diagnostics) ? status.pilot_diagnostics : [];
    return diagnostics.some((item) => {
      const payload = item?.payload || {};
      if (item.event === 'onLiveStatus' && Number(payload.status) === 2) return true;
      if (item.event !== 'liveshareStartLive') return false;
      return Number(payload?.result?.code) === 0;
    });
  }

  async function ensurePilotStreaming(streamUrl) {
    $('rtmpAutoHint').textContent = '正在通过 DJI Cloud API 写入 Pilot 2 推流地址…';
    try {
      const result = await requestPilotLive('start', streamUrl);
      $('rtmpAutoHint').textContent = result.message || 'Pilot 2 已开始向本机推流';
      return result.stream_url || streamUrl;
    } catch (error) {
      let status = null;
      try { status = await getPilotCloudStatus(); } catch (_) {}
      if (pilotStatusShowsJsBridgeStreaming(status) || /video_id/i.test(error.message || '')) {
        $('rtmpAutoHint').textContent = 'Pilot 2 已通过开放平台页面开始推流，正在接收视频…';
        return streamUrl;
      }
      throw error;
    }
  }

  function nextAutomaticStream() {
    const next = state.rtmp.autoQueue.shift();
    if (!next) {
      setManualStreamVisible(true, '自动连接没有收到视频，请按下方提示检查一次');
      return;
    }
    beginStreamConnection(next, true);
  }

  function failStreamAttempt(message) {
    const rtmp = state.rtmp;
    if (!rtmp.running || rtmp.attemptFailed) return;
    rtmp.attemptFailed = true;
    const remaining = [...rtmp.autoQueue];
    const automatic = rtmp.automatic;
    stopRtmp({ quiet: true });
    rtmp.autoQueue = remaining;
    rtmp.automatic = automatic;
    if (automatic && remaining.length) {
      $('rtmpAutoHint').textContent = '第一个地址未收到视频，正在自动尝试备用地址…';
      setTimeout(nextAutomaticStream, 250);
      return;
    }
    setManualStreamVisible(true, message || '自动连接没有收到视频，请按下方提示检查一次');
    toast(message || '没有收到视频，已打开简易手动设置', 'error');
  }

  function startRtmpPlayback(url) {
    if (!url || state.rtmp.player || !state.rtmp.running) return;
    const video = $('rtmpVideo');
    const player = flvjs.createPlayer(
      { type: 'flv', isLive: true, url: `/recognition/api/rtmp/flv/?url=${encodeURIComponent(url)}` },
      { enableStashBuffer: false, stashInitialSize: 128, lazyLoad: false }
    );
    state.rtmp.player = player;
    const revealVideo = () => {
      if (!state.rtmp.running) return;
      clearTimeout(state.rtmp.failureTimer);
      state.rtmp.confirmed = true;
      state.rtmp.attemptFailed = false;
      state.rtmp.autoQueue = [];
      rememberWorkingStream(url);
      $('rtmpPlaceholder').classList.add('hidden');
      $('rtmpLive').classList.remove('hidden');
      $('rtmpAutoHint').textContent = '图传已自动连接';
      $('rtmpManualToggle').classList.add('hidden');
      $('rtmpManualPanel').classList.add('hidden');
      setStatus('rtmpStatus', '识别中', 'active');
      if (!state.rtmp.overlayRaf) state.rtmp.overlayRaf = requestAnimationFrame(renderRtmpOverlay);
      startRtmpCapture(video);
    };
    video.addEventListener('loadeddata', revealVideo, { once: true });
    video.addEventListener('playing', revealVideo, { once: true });
    player.on(flvjs.Events.ERROR, (type, detail) => {
      $('rtmpConnection').textContent = `播放链路异常：${detail || type}`;
      failStreamAttempt(`没有收到图传（${detail || type}），请按下方提示检查`);
    });
    player.attachMediaElement(video);
    player.load();
    player.play().then(() => {
      revealVideo();
      video.addEventListener('loadedmetadata', () => prepareCanvas(video, $('rtmpOverlay')), { once: true });
      cancelAnimationFrame(state.rtmp.overlayRaf);
      state.rtmp.overlayRaf = requestAnimationFrame(renderRtmpOverlay);
    }).catch((error) => failStreamAttempt(`图传无法播放：${error.message || error}`));
  }

  function stopRtmp(options = {}) {
    const rtmp = state.rtmp;
    rtmp.running = false;
    clearTimeout(rtmp.failureTimer);
    clearInterval(rtmp.pingTimer);
    cancelAnimationFrame(rtmp.overlayRaf);
    cancelAnimationFrame(rtmp.captureRaf);
    rtmp.captureRaf = 0;
    if (rtmp.player) {
      try { rtmp.player.pause(); rtmp.player.unload(); rtmp.player.detachMediaElement(); rtmp.player.destroy(); } catch (_) {}
      rtmp.player = null;
    }
    if (rtmp.ws) {
      try { rtmp.ws.send(JSON.stringify({ type: 'stop' })); rtmp.ws.close(); } catch (_) {}
    rtmp.ws = null;
    }
    $('rtmpVideo').removeAttribute('src');
    $('rtmpVideo').load();
    $('rtmpPlaceholder').classList.remove('hidden');
    $('rtmpLive').classList.add('hidden');
    $('rtmpStart').classList.remove('hidden');
    $('rtmpStart').classList.remove('connecting');
    $('rtmpStart').disabled = false;
    $('rtmpStop').classList.add('hidden');
    $('rtmpSummarize').disabled = true;
    $('rtmpConnection').textContent = options.quiet ? '正在尝试其他连接方式' : '等待一键连接';
    $('rtmpLatencyLabel').textContent = '延迟范围';
    $('rtmpE2e').textContent = '--';
    $('rtmpService').textContent = '--';
    $('rtmpRtt').textContent = '--';
    $('rtmpLatencyHint').textContent = '连接后将自动判断时间戳能力';
    setStatus('rtmpStatus', '未连接');
    rtmp.pendingUrl = '';
    rtmp.confirmed = false;
    rtmp.attemptFailed = false;
    if (!options.keepQueue) { rtmp.autoQueue = []; rtmp.automatic = false; }
    rtmp.captureCanvas = null; rtmp.lastCaptureAt = 0; rtmp.frameSeq = 0;
    rtmp.overlayFrom = []; rtmp.overlayTarget = []; rtmp.overlayOcr = []; rtmp.lastOverlayResultAt = 0;
    $('rtmpOverlay').getContext('2d').clearRect(0, 0, $('rtmpOverlay').width, $('rtmpOverlay').height);
  }

  function stopRtmpByUser() {
    const wasRunning = state.rtmp.running || state.rtmp.confirmed;
    stopRtmp();
    if (wasRunning) {
      requestPilotLive('stop').catch((error) => {
        if (!/video[_ ]?id/i.test(error.message || '')) {
          toast(`Pilot 2 停止推流未确认：${error.message}`, 'error');
        }
      });
    }
  }

  function beginStreamConnection(rawUrl, automatic = false) {
    const url = normalizeStreamUrl(rawUrl);
    if (!url) {
      setManualStreamVisible(true, '地址格式无法识别，请粘贴完整直播地址或只输入 IP');
      toast('地址格式无法识别', 'error');
      return;
    }
    if (!window.flvjs?.isSupported()) return toast('当前浏览器不支持 FLV 直播播放', 'error');
    if (state.rtmp.running) stopRtmp({ quiet: true, keepQueue: true });
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${protocol}//${location.host}/ws/recognition/rtmp/`);
    state.rtmp.ws = ws;
    state.rtmp.pendingUrl = url;
    state.rtmp.running = true;
    state.rtmp.automatic = automatic;
    state.rtmp.attemptFailed = false;
    state.rtmp.confirmed = false;
    $('rtmpStart').classList.add('hidden');
    $('rtmpStop').classList.remove('hidden');
    $('rtmpManualToggle').classList.add('hidden');
    $('rtmpManualPanel').classList.add('hidden');
    $('rtmpSummarize').disabled = false;
    $('rtmpConnection').textContent = '正在连接图传';
    $('rtmpAutoHint').textContent = automatic ? '正在自动查找视频，请稍候…' : '正在使用手动地址连接…';
    state.rtmp.failureTimer = setTimeout(() => {
      if (state.rtmp.running && !state.rtmp.confirmed) {
        failStreamAttempt('10 秒内没有收到视频，请按下方两步检查');
      }
    }, 10000);
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: 'start', rtmp_url: url, ...liveOptions('rtmp') }));
      // Player is the only RTMP subscriber. Frames captured from it are also used
      // for inference, so playback does not need to wait for model prewarming.
      startRtmpPlayback(url);
      state.rtmp.pingTimer = setInterval(() => ws.readyState === WebSocket.OPEN && ws.send(JSON.stringify({ type: 'latency_ping', client_send_epoch_ms: Date.now() })), 2000);
    };
    ws.onmessage = (message) => {
      const event = JSON.parse(message.data);
      if (event.type === 'latency_pong') {
        const t3 = Date.now();
        const t0 = Number(event.client_send_epoch_ms);
        const s1 = Number(event.server_receive_epoch_ms);
        const s2 = Number(event.server_send_epoch_ms);
        state.rtmp.rttMs = Math.max(0, (t3 - t0) - (s2 - s1));
        state.rtmp.offsetMs = ((s1 - t0) + (s2 - t3)) / 2;
        $('rtmpRtt').textContent = `${Math.round(state.rtmp.rttMs)} ms`;
      } else {
        handleLiveEvent('rtmp', event);
      }
    };
    ws.onerror = () => failStreamAttempt('识别服务连接失败，请确认系统已经启动');
    ws.onclose = () => { if (state.rtmp.running) failStreamAttempt('连接意外中断，请重新连接'); };
  }

  $('rtmpStart').addEventListener('click', async () => {
    const button = $('rtmpStart');
    button.disabled = true;
    button.classList.add('connecting');
    $('rtmpAutoHint').textContent = '正在检测接收地址…';
    try {
      await refreshComputerIp();
      const generated = normalizeStreamUrl($('computerIp').dataset.rtmpUrl);
      let saved = '';
      try { saved = normalizeStreamUrl(localStorage.getItem(streamUrlStorageKey)); } catch (_) {}
      let savedMatchesCurrentHost = false;
      try { savedMatchesCurrentHost = Boolean(saved && generated && new URL(saved).hostname === new URL(generated).hostname); } catch (_) {}
      const preferSaved = /^rtsps?:\/\//i.test(saved) || savedMatchesCurrentHost;
      const legacy = generated ? generated.replace(/\/live\/drone$/i, '/live/stream') : '';
      const ordered = preferSaved ? [saved, generated, legacy] : [generated, saved, legacy];
      state.rtmp.autoQueue = [...new Set(ordered.filter(Boolean))];
      state.rtmp.automatic = true;
      if (!state.rtmp.autoQueue.length) {
        setManualStreamVisible(true, '没有检测到接收地址，请先连接遥控器热点');
        return;
      }
      const pilotPushUrl = normalizeStreamUrl($('computerIp').dataset.pilotPushUrl || generated);
      if (pilotPushUrl) {
        const actualPushUrl = normalizeStreamUrl(await ensurePilotStreaming(pilotPushUrl));
        if (actualPushUrl) {
          state.rtmp.autoQueue = [
            actualPushUrl,
            ...state.rtmp.autoQueue.filter((item) => item !== actualPushUrl),
          ];
        }
      }
      nextAutomaticStream();
    } catch (error) {
      setManualStreamVisible(true, `Pilot 2 自动推流未完成：${error.message}`);
      toast(error.message, 'error');
    } finally {
      if (!state.rtmp.running) {
        button.disabled = false;
        button.classList.remove('connecting');
      }
    }
  });
  $('rtmpStop').addEventListener('click', stopRtmpByUser);
  $('rtmpManualToggle').addEventListener('click', () => setManualStreamVisible(true));
  $('rtmpManualCancel').addEventListener('click', () => setManualStreamVisible(false));
  $('rtmpManualStart').addEventListener('click', () => {
    const raw = $('rtmpUrl').value.trim() || $('computerIp').dataset.pilotPushUrl;
    const url = normalizeStreamUrl(raw);
    if (!url) return toast('请粘贴完整地址，或者只输入接收设备 IP', 'error');
    state.rtmp.autoQueue = [];
    state.rtmp.automatic = false;
    beginStreamConnection(url, false);
  });
  $('rtmpUrl').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { event.preventDefault(); $('rtmpManualStart').click(); }
  });
  $('rtmpSummarize').addEventListener('click', () => state.rtmp.ws?.send(JSON.stringify({ type: 'llm_now' })));

  // The controller app arms a server-side worker.  Once Pilot 2 acknowledges
  // the command, this already-open workstation page moves straight into live
  // playback; the operator never needs to press the web "connect" button.
  let workflowPlaybackRevision = 0;
  async function followControllerWorkflow() {
    try {
      const status = await getPilotCloudStatus();
      const workflow = status?.auto_live || {};
      const revision = Number(workflow.updated_epoch_ms || 0);
      if (!workflow.playback_ready || !workflow.stream_url || !revision) return;
      if (revision === workflowPlaybackRevision || state.rtmp.running) return;

      workflowPlaybackRevision = revision;
      const streamUrl = normalizeStreamUrl(workflow.stream_url);
      if (!streamUrl) return;
      switchView('rtmp');
      state.rtmp.autoQueue = [streamUrl];
      state.rtmp.automatic = true;
      $('rtmpAutoHint').textContent = '遥控器已确认推流，正在自动接收图传…';
      nextAutomaticStream();
    } catch (_) {
      // Normal while the service is starting or the user is navigating away.
    }
  }
  followControllerWorkflow();
  setInterval(followControllerWorkflow, 1500);

  function openDrawer(drawer) {
    document.querySelectorAll('.drawer video').forEach((video) => video.pause());
    document.querySelectorAll('.drawer.open').forEach((item) => item.classList.remove('open'));
    drawer.classList.add('open');
    drawer.setAttribute('aria-hidden', 'false');
    $('drawerBackdrop').classList.remove('hidden');
  }
  function closeDrawers() {
    document.querySelectorAll('.drawer video').forEach((video) => video.pause());
    document.querySelectorAll('.drawer.open').forEach((item) => { item.classList.remove('open'); item.setAttribute('aria-hidden', 'true'); });
    $('drawerBackdrop').classList.add('hidden');
  }
  document.querySelectorAll('[data-drawer-close]').forEach((button) => button.addEventListener('click', closeDrawers));
  $('drawerBackdrop').addEventListener('click', closeDrawers);

  function configStatus(data) {
    const status = $('configStatus');
    status.className = `config-status ${data.deepseek_has_key ? '' : 'warning'}`;
    const source = { environment: '环境变量', file: '本地配置', missing: '未配置' }[data.deepseek_key_source] || '未知';
    status.innerHTML = `<i></i><span><strong>${escapeHtml(data.connection_name || '默认语义服务')}</strong><small>${data.deepseek_has_key ? '已配置' : '缺少 API Key'} · ${escapeHtml(data.deepseek_model || '未选择模型')} · ${source}</small></span>`;
    $('configKeyHint').textContent = data.deepseek_has_key ? `当前密钥：${data.deepseek_api_key_masked}` : '密钥只保存在服务器本地配置中';
  }
  let configPresets = [];
  function configDraft(extra = {}) {
    return {
      connection_name: $('configName').value.trim(), provider: $('configProvider').value,
      deepseek_api_key: $('configKey').value.trim(), deepseek_base_url: $('configBaseUrl').value.trim(),
      deepseek_model: $('configModel').value.trim(), deepseek_timeout_seconds: $('configTimeout').value,
      deepseek_max_retries: $('configRetries').value, deepseek_temperature: $('configTemperature').value,
      deepseek_top_p: $('configTopP').value, deepseek_max_tokens: $('configMaxTokens').value,
      deepseek_max_input_tokens: $('configMaxInput').value,
      deepseek_organization: $('configOrganization').value.trim(), ...extra,
    };
  }
  function setConfigTestResult(kind, title, detail) {
    const result = $('configTestResult');
    result.className = `connection-test-result ${kind || ''}`;
    result.innerHTML = `<span>${escapeHtml(title)}</span><small>${escapeHtml(detail)}</small>`;
  }
  async function loadConfig() {
    try {
      const data = await jsonFetch('/recognition/api/config/');
      configStatus(data);
      configPresets = data.provider_presets || [];
      $('configProvider').innerHTML = configPresets.map((preset) => `<option value="${escapeHtml(preset.id)}">${escapeHtml(preset.name)}</option>`).join('');
      $('configProvider').value = data.provider || 'deepseek';
      $('configName').value = data.connection_name || '默认语义服务';
      $('configBaseUrl').value = data.deepseek_base_url || '';
      $('configModel').value = data.deepseek_model || '';
      $('configTimeout').value = data.deepseek_timeout_seconds ?? 20;
      $('configRetries').value = data.deepseek_max_retries ?? 1;
      $('configTemperature').value = data.deepseek_temperature ?? .3;
      $('configTopP').value = data.deepseek_top_p ?? 1;
      $('configMaxTokens').value = data.deepseek_max_tokens ?? 512;
      $('configMaxInput').value = data.deepseek_max_input_tokens ?? 2048;
      $('configOrganization').value = data.deepseek_organization || '';
      setConfigTestResult('', '尚未验证当前配置', '测试使用当前输入框草稿，无需先保存');
    } catch (error) { toast(error.message, 'error'); }
  }
  $('openConfig').addEventListener('click', () => { openDrawer($('configDrawer')); loadConfig(); });
  $('toggleConfigKey').addEventListener('click', () => {
    const input = $('configKey');
    input.type = input.type === 'password' ? 'text' : 'password';
    $('toggleConfigKey').textContent = input.type === 'password' ? '显示' : '隐藏';
  });
  $('configProvider').addEventListener('change', () => {
    const preset = configPresets.find((item) => item.id === $('configProvider').value);
    if (!preset || preset.id === 'custom') return;
    $('configBaseUrl').value = preset.base_url;
    $('configModel').value = preset.model;
    if (!$('configName').value.trim() || $('configName').value === '默认语义服务') $('configName').value = `${preset.name} 语义服务`;
    setConfigTestResult('', '配置已修改', '请测试连接后再保存');
  });
  $('configSave').addEventListener('click', async () => {
    try {
      const data = await jsonFetch('/recognition/api/config/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configDraft()) });
      $('configKey').value = '';
      configStatus(data);
      toast('模型服务配置已保存', 'success');
    } catch (error) { toast(error.message, 'error'); }
  });
  $('configTest').addEventListener('click', async () => {
    const button = $('configTest');
    button.disabled = true; button.textContent = '测试中';
    setConfigTestResult('', '正在验证连接', '检查鉴权、模型调用与响应时间');
    try {
      const data = await jsonFetch('/recognition/api/config/test/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configDraft()) });
      setConfigTestResult('success', '连接与模型调用正常', `${data.model} · ${data.latency_ms} ms`);
      toast(`连接成功，响应 ${data.latency_ms} ms`, 'success');
    } catch (error) { setConfigTestResult('error', '连接验证失败', error.message); toast(error.message, 'error'); }
    finally { button.disabled = false; button.textContent = '测试连接'; }
  });
  $('configFetchModels').addEventListener('click', async () => {
    const button = $('configFetchModels');
    button.disabled = true; button.textContent = '读取中';
    try {
      const data = await jsonFetch('/recognition/api/config/models/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configDraft()) });
      $('configModelOptions').innerHTML = data.models.map((model) => `<option value="${escapeHtml(model)}"></option>`).join('');
      $('configModelsHint').textContent = `已读取 ${data.total} 个模型，可输入关键词选择`;
      toast(`已读取 ${data.total} 个模型`, 'success');
    } catch (error) { $('configModelsHint').textContent = error.message; toast(error.message, 'error'); }
    finally { button.disabled = false; button.textContent = '获取模型'; }
  });
  $('configClearKey').addEventListener('click', async () => {
    if (!confirm('确定移除本地保存的 API Key？环境变量不会受到影响。')) return;
    try {
      const data = await jsonFetch('/recognition/api/config/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configDraft({ clear_api_key: true })) });
      configStatus(data); toast('本地密钥已移除', 'success');
    } catch (error) { toast(error.message, 'error'); }
  });

  let searchTimer;
  async function loadHistory() {
    const history = state.history;
    const params = new URLSearchParams({ limit: history.limit, offset: history.offset });
    if (history.source) params.set('source', history.source);
    if (history.query) params.set('q', history.query);
    try {
      const data = await jsonFetch(`/recognition/api/history/?${params}`);
      history.records = data.records || [];
      history.total = data.total || 0;
      $('historyRetention').value = String(data.retention_days ?? 30);
      $('historyTotal').textContent = history.total;
      $('historyPage').textContent = `第 ${Math.floor(history.offset / history.limit) + 1} 页`;
      $('historyPrev').disabled = history.offset === 0;
      $('historyNext').disabled = history.offset + history.limit >= history.total;
      $('historyRange').textContent = history.total ? `显示 ${history.offset + 1}-${Math.min(history.total, history.offset + history.limit)}` : '按更新时间排序';
      $('historyBody').innerHTML = history.records.map((record) => `
        <tr data-history-id="${record.id}"><td><strong class="history-title">${escapeHtml(record.title)}</strong><span class="history-sub">${escapeHtml(record.status_label)} · ${record.event_count} 次结果更新${record.has_video ? ' · 可回放' : ''}</span></td><td><span class="source-pill">${escapeHtml(record.source_label)}</span></td><td><span class="history-preview">${escapeHtml(record.preview || '暂无可展示内容')}</span></td><td><span class="history-preview">${escapeHtml(record.updated_at)}</span></td><td><button class="row-delete" data-delete-id="${record.id}" title="删除"><svg><use href="#i-trash"/></svg></button></td></tr>`).join('');
      $('historyEmpty').classList.toggle('hidden', history.records.length > 0);
      $('historyExport').href = `/recognition/api/history/export/?format=csv&${params}`;
    } catch (error) { toast(error.message, 'error'); }
  }
  $('historySearch').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { state.history.query = $('historySearch').value.trim(); state.history.offset = 0; loadHistory(); }, 280);
  });
  $('historyFilters').addEventListener('click', (event) => {
    const button = event.target.closest('[data-source]'); if (!button) return;
    $('historyFilters').querySelectorAll('button').forEach((item) => item.classList.toggle('active', item === button));
    state.history.source = button.dataset.source; state.history.offset = 0; loadHistory();
  });
  $('historyPrev').addEventListener('click', () => { state.history.offset = Math.max(0, state.history.offset - state.history.limit); loadHistory(); });
  $('historyNext').addEventListener('click', () => { state.history.offset += state.history.limit; loadHistory(); });
  $('historyRetention').addEventListener('change', async () => {
    const select = $('historyRetention');
    select.disabled = true;
    try {
      const data = await jsonFetch('/recognition/api/history/retention/', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ retention_days: Number(select.value) }),
      });
      const label = Number(select.value) === 0 ? '永久保留' : `保留 ${select.value} 天`;
      toast(`视频已设置为${label}${data.removed ? `，并清理 ${data.removed} 个到期文件` : ''}`, 'success');
      loadHistory();
    } catch (error) { toast(error.message, 'error'); loadHistory(); }
    finally { select.disabled = false; }
  });

  function showHistory(record) {
    state.history.selected = record;
    $('historyDetailTitle').textContent = record.title;
    $('historyDetailMeta').textContent = `${record.source_label} · ${record.updated_at} · ${record.status_label}`;
    const videoBlock = record.has_video
      ? `<section class="detail-block"><h3>历史视频</h3><video class="history-video" controls preload="metadata" playsinline src="${escapeHtml(record.video_url)}"></video><p class="history-video-meta">${escapeHtml(record.video_original_name)} · ${formatBytes(record.video_size)}${record.video_expires_at ? ` · 保留至 ${escapeHtml(record.video_expires_at)}` : ' · 永久保留'} · <a href="${escapeHtml(record.video_url)}" download>下载原视频</a></p></section>`
      : (record.source_type === 'video' ? '<section class="detail-block"><h3>历史视频</h3><p class="muted">视频文件已按保留策略删除，识别结果仍为你保留。</p></section>' : '');
    $('historyDetailBody').innerHTML = `
      ${videoBlock}
      <section class="detail-block"><h3>场景结论</h3><p>${escapeHtml(record.llm_summary || '暂无语义总结')}</p></section>
      <section class="detail-block"><h3>检测目标</h3><div class="tag-list">${(record.objects || []).length ? record.objects.map((item) => `<span class="tag">${escapeHtml(item)}</span>`).join('') : '<span class="muted">未检测到目标</span>'}</div></section>
      <section class="detail-block"><h3>识别文字</h3><p>${escapeHtml(record.ocr_text || '未识别到文字')}</p></section>
      <section class="detail-block"><h3>会话信息</h3><p>创建时间：${escapeHtml(record.created_at)}\n更新时间：${escapeHtml(record.updated_at)}\n结果更新：${record.event_count} 次</p></section>`;
    openDrawer($('historyDrawer'));
  }
  async function deleteHistory(id) {
    if (!confirm('确定删除这条识别会话？此操作不可恢复。')) return;
    try { await jsonFetch(`/recognition/api/history/${id}/`, { method: 'DELETE' }); closeDrawers(); toast('历史会话已删除', 'success'); loadHistory(); }
    catch (error) { toast(error.message, 'error'); }
  }
  $('historyBody').addEventListener('click', (event) => {
    const deleteButton = event.target.closest('[data-delete-id]');
    if (deleteButton) { event.stopPropagation(); deleteHistory(deleteButton.dataset.deleteId); return; }
    const row = event.target.closest('[data-history-id]');
    if (row) showHistory(state.history.records.find((record) => String(record.id) === row.dataset.historyId));
  });
  $('historyDetailDelete').addEventListener('click', () => state.history.selected && deleteHistory(state.history.selected.id));
  $('historyClear').addEventListener('click', async () => {
    const scope = state.history.source ? '当前类型' : '全部';
    if (!confirm(`确定清空${scope}历史记录？此操作不可恢复。`)) return;
    const body = new URLSearchParams(); if (state.history.source) body.set('source', state.history.source);
    try { const data = await jsonFetch('/recognition/api/history/clear/', { method: 'POST', body }); toast(`已删除 ${data.deleted} 条记录`, 'success'); state.history.offset = 0; loadHistory(); }
    catch (error) { toast(error.message, 'error'); }
  });

  window.addEventListener('beforeunload', () => {
    clearTimeout(deviceStatusRetry);
    deviceStatusSocket?.close();
    if (state.camera.running) stopCamera();
    if (state.rtmp.running) {
      // Closing or refreshing the browser must not stop a flight's live
      // stream.  Explicitly pressing "stop" remains the only stop command.
      stopRtmp({ quiet: true });
    }
  });
})();
