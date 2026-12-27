// macOS owns the pairing dialog and bond. Remember only CoreBluetooth's
// opaque local identifier for a user-selected pen verified through PnP.
import AppKit
import Combine
import CoreBluetooth
import SwiftUI

final class LenovoPenConnection: NSObject, ObservableObject,
                                          CBCentralManagerDelegate, CBPeripheralDelegate {
    static let shared = LenovoPenConnection()
    private let savedKey = "TB.lastVerifiedPenPeripheral"
    struct Candidate: Identifiable {
        let peripheral: CBPeripheral
        let name: String
        let rssi: Int
        let advertisedPenName: Bool
        var id: UUID { peripheral.identifier }
    }

    @Published private(set) var candidates: [Candidate] = []
    @Published private(set) var message = "把笔吸在充电位置，开启蓝牙后查找。"
    @Published private(set) var active = false
    @Published private(set) var needsBluetoothAccess = false
    private var manager: CBCentralManager?
    private var target: CBPeripheral?
    private var timeout: DispatchWorkItem?
    private var pairingRequested = false
    private var hid: CBService?
    private var reconnectID: UUID?
    private var requirePnP = false
    private var stoppedByUser = false
    private var closingMessage: String?
    private var verified = false
    private var suspended = true
    private var dockIdentity = false
    private var continuous: CBCharacteristic?
    private var wantsFriction = false
    private var sentFriction = false
    private var writePending = false
    private let hapticID = CBUUID(string: "00000000-000F-11E1-9AB4-0002A5D5C51B")
    private let continuousID = CBUUID(string: "00000006-000F-11E1-9AB4-0002A5D5C51B")
    private let infoID = CBUUID(string: "180A")
    private let pnpID = CBUUID(string: "2A50")
    private let hidID = CBUUID(string: "1812")
    private let reportMap = CBUUID(string: "2A4B")

    func search() {
        guard !active else { return }
        let access = CBManager.authorization
        if access == .denied || access == .restricted {
            explainBluetoothAccess(access)
            return
        }
        // Let CoreBluetooth present the system prompt on first use.
        stoppedByUser = false
        needsBluetoothAccess = false
        active = true
        message = "等待蓝牙就绪…"
        manager = CBCentralManager(delegate: self, queue: .main)
        deadline(30, "未找到原装笔。请检查磁吸位置、电量和系统蓝牙设置。")
    }

    private func endPairingMode() {
        guard pairingRequested else { return }
        pairingRequested = false
        _ = OPDTelemetryBridge.setPenPairing(false)
    }

    func screenDidSleep() {
        suspended = true
        dockIdentity = false
        setContact(false)
        if active && !verified { cancel() }
    }

    func leaveSettings() {
        // Keep a verified pen available while the user writes in another app.
        if !verified { cancel() }
    }

    func stopByUser() {
        stoppedByUser = true
        cancel()
    }

    func observePenActivity(_ value: UInt32) {
        suspended = false
        let identity = (value & 3) == 3
        let arrived = identity && !dockIdentity
        dockIdentity = identity
        if value & 3 == 1 { stoppedByUser = false }
        if value & 2 != 0 { setContact(false) }
        // The dock reports a packet, not a CoreBluetooth UUID. It can trigger
        // retrieval of the previous selection, never choose a nearby device.
        guard arrived, !active, !stoppedByUser, CBManager.authorization == .allowedAlways,
              let saved = UserDefaults.standard.string(forKey: savedKey),
              let uuid = UUID(uuidString: saved) else { return }
        reconnectID = uuid
        requirePnP = true
        active = true
        message = "正在回连上次选择的手写笔…"
        manager = CBCentralManager(delegate: self, queue: .main,
            options: [CBCentralManagerOptionShowPowerAlertKey: false])
        deadline(30, "上次选择的手写笔未连接，请重新查找。")
    }

    func setContact(_ down: Bool) {
        wantsFriction = down && !suspended && verified && continuous != nil && closingMessage == nil
        sendFrictionIfNeeded()
    }

    private func sendFrictionIfNeeded() {
        guard wantsFriction != sentFriction, !writePending, let pen = target,
              pen.state == .connected, let field = continuous else { return }
        let type: CBCharacteristicWriteType
        if field.properties.contains(.write) {
            type = .withResponse
            writePending = true
        } else if field.properties.contains(.writeWithoutResponse), pen.canSendWriteWithoutResponse {
            type = .withoutResponse
        } else { return }
        // Lenovo continuous writing characteristic: ballpoint, stock level,
        // friction on, stylus. Stop uses the all-zero command on the same field.
        let command = wantsFriction ? Data([32, 5, 1, 1]) : Data([0, 0, 0, 0])
        sentFriction = wantsFriction
        pen.writeValue(command, for: field, type: type)
    }

    func peripheralIsReady(toSendWriteWithoutResponse peripheral: CBPeripheral) {
        guard peripheral === target else { return }
        sendFrictionIfNeeded()
        finishStopIfReady()
    }

    func peripheral(_ peripheral: CBPeripheral, didWriteValueFor field: CBCharacteristic, error: Error?) {
        guard peripheral === target, field === continuous else { return }
        writePending = false
        if error != nil {
            continuous = nil
            sentFriction = false
            wantsFriction = false
            message = "笔触振动写入失败，书写输入仍可使用。"
        } else {
            sendFrictionIfNeeded()
        }
        finishStopIfReady()
    }

    func cancel(_ text: String = "已停止。") {
        closingMessage = text
        setContact(false)
        finishStopIfReady()
    }

    private func finishStopIfReady() {
        guard let text = closingMessage else { return }
        // A lift or cancellation may race the acknowledgement of the start.
        // Drain the stop before dropping the last reference to this connection.
        if manager?.state == .poweredOn && target?.state == .connected &&
            (writePending || sentFriction) { return }
        closingMessage = nil
        verified = false
        requirePnP = false
        reconnectID = nil
        continuous = nil
        writePending = false
        sentFriction = false
        endPairingMode()
        timeout?.cancel()
        timeout = nil
        manager?.stopScan()
        target?.delegate = nil
        if let target { manager?.cancelPeripheralConnection(target) }
        manager?.delegate = nil
        manager = nil
        target = nil
        hid = nil
        candidates = []
        active = false
        needsBluetoothAccess = false
        message = text
    }

    private func explainBluetoothAccess(_ access: CBManagerAuthorization, requestDenied: Bool = false) {
        // The manager can reject a request even when the app's authorization reads as allowed.
        let text: String
        switch access {
        case .restricted:
            text = "系统限制了触控中心的蓝牙访问，无法扫描。"
        case .denied:
            text = requestDenied ? "系统拒绝了触控中心的蓝牙请求。" : "系统当前未允许触控中心访问蓝牙，尚未开始扫描。"
        case .notDetermined:
            text = requestDenied ? "蓝牙授权尚未确定，本次请求未获允许。" : "蓝牙授权尚未确定，尚未开始扫描。"
        case .allowedAlways:
            text = "蓝牙权限显示已允许，但系统拒绝了本次请求。"
        @unknown default:
            text = "无法确认触控中心的蓝牙授权状态。"
        }
        cancel(text)
        needsBluetoothAccess = true
    }

    private func deadline(_ seconds: Int, _ text: String) {
        timeout?.cancel()
        let task = DispatchWorkItem { [weak self] in self?.cancel(text) }
        timeout = task
        DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(seconds), execute: task)
    }

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        guard central === manager else { return }
        switch central.state {
        case .poweredOn:
            guard target == nil, !central.isScanning else { return }
            let authorization = CBManager.authorization
            guard authorization == .allowedAlways else {
                explainBluetoothAccess(authorization)
                return
            }
            if let id = reconnectID {
                guard let pen = central.retrievePeripherals(withIdentifiers: [id])
                    .first(where: { $0.identifier == id }) else {
                    cancel("系统已找不到上次选择的笔，请重新查找。")
                    return
                }
                beginConnection(pen)
                return
            }
            if !pairingRequested {
                pairingRequested = OPDTelemetryBridge.setPenPairing(true)
            }
            message = "正在查找原装笔，请选择自己的设备。"
            central.scanForPeripherals(withServices: nil)
        case .unknown: break
        case .unauthorized: explainBluetoothAccess(CBManager.authorization, requestDenied: true)
        case .poweredOff: cancel("请先开启系统蓝牙。")
        default: cancel("蓝牙暂不可用，请在系统设置中检查。")
        }
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        guard central === manager, central.isScanning, target == nil,
              (advertisementData[CBAdvertisementDataIsConnectable] as? NSNumber)?.boolValue != false,
              !candidates.contains(where: { $0.id == peripheral.identifier }) else { return }
        let advertised = advertisementData[CBAdvertisementDataLocalNameKey] as? String ?? peripheral.name
        let services = advertisementData[CBAdvertisementDataServiceUUIDsKey] as? [CBUUID] ?? []
        let name: String
        let named: Bool
        if let advertised, advertised == "Lenovo Tab Pen Pro" || advertised == "Lenovo Tab Pen Pro 2" {
            name = advertised
            named = true
        } else if dockIdentity && services.contains(hapticID) {
            name = "触觉服务设备（待核对）"
            named = false
        } else { return }
        candidates.append(Candidate(peripheral: peripheral, name: name, rssi: RSSI.intValue,
                                    advertisedPenName: named))
        deadline(30, "选择超时，请重新查找。")
    }

    func connect(_ pen: Candidate) {
        guard let manager, manager.state == .poweredOn, target == nil,
              candidates.contains(where: { $0.peripheral === pen.peripheral }) else { return }
        manager.stopScan()
        endPairingMode()
        candidates = []
        requirePnP = !pen.advertisedPenName
        message = "正在连接 \(pen.name)。若系统弹出配对请求，请核对并确认。"
        beginConnection(pen.peripheral)
    }

    private func beginConnection(_ pen: CBPeripheral) {
        guard let manager else { return }
        target = pen
        pen.delegate = self
        deadline(60, "连接或配对超时。请在系统蓝牙设置中核对。")
        manager.connect(pen, options: nil)
    }

    func centralManager(_ central: CBCentralManager, didConnect peripheral: CBPeripheral) {
        guard central === manager, peripheral === target else { return }
        message = "蓝牙已连接，正在检查手写笔服务。"
        peripheral.discoverServices([infoID, hidID, hapticID])
    }

    func centralManager(_ central: CBCentralManager, didFailToConnect peripheral: CBPeripheral,
                        error: Error?) {
        guard central === manager, peripheral === target else { return }
        cancel("无法连接手写笔，请在系统蓝牙设置中检查。")
    }

    func centralManager(_ central: CBCentralManager, didDisconnectPeripheral peripheral: CBPeripheral,
                        error: Error?) {
        guard central === manager, peripheral === target else { return }
        cancel("手写笔已断开。")
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverServices error: Error?) {
        guard peripheral === target else { return }
        guard error == nil else { return systemPairing() }
        hid = peripheral.services?.first { $0.uuid == hidID }
        if let info = peripheral.services?.first(where: { $0.uuid == infoID }) {
            peripheral.discoverCharacteristics([pnpID], for: info)
        } else if !requirePnP {
            checkHID(peripheral)
        } else {
            cancel("无法核对上次选择的手写笔，请重新查找。")
        }
    }

    private func checkHID(_ peripheral: CBPeripheral) {
        // macOS may reserve HID services for the system Bluetooth stack.
        guard let hid else { return systemPairing() }
        peripheral.discoverCharacteristics([reportMap], for: hid)
    }

    func peripheral(_ peripheral: CBPeripheral, didDiscoverCharacteristicsFor service: CBService,
                    error: Error?) {
        guard peripheral === target else { return }
        if service.uuid == hapticID {
            guard verified, error == nil else { return }
            continuous = service.characteristics?.first {
                $0.uuid == continuousID && ($0.properties.contains(.write) || $0.properties.contains(.writeWithoutResponse))
            }
            return
        }
        let info = service.uuid == infoID
        let uuid = info ? pnpID : reportMap
        guard error == nil,
              let field = service.characteristics?.first(where: { $0.uuid == uuid }),
              field.properties.contains(.read) else {
            if info && error == nil && !requirePnP { checkHID(peripheral) } else { systemPairing() }
            return
        }
        // Reading an encryption-required HID report map lets macOS initiate
        // pairing. There is no write of a PIN or vendor-specific command.
        message = "请留意系统配对提示，只确认自己的手写笔。"
        peripheral.readValue(for: field)
    }

    func peripheral(_ peripheral: CBPeripheral, didUpdateValueFor characteristic: CBCharacteristic,
                    error: Error?) {
        guard peripheral === target else { return }
        guard error == nil, let data = characteristic.value, !data.isEmpty else {
            return systemPairing()
        }
        if characteristic.uuid == pnpID {
            // Bluetooth PnP ID, USB vendor namespace. Version bytes are variable.
            guard data.count == 7, data.starts(with: [0x02, 0xef, 0x17, 0xa1, 0x61]) else {
                return cancel("设备标识与原装振动笔不符，已停止连接。")
            }
            verified = true
            if reconnectID == nil {
                UserDefaults.standard.set(peripheral.identifier.uuidString, forKey: savedKey)
            }
            if let service = peripheral.services?.first(where: { $0.uuid == hapticID }) {
                peripheral.discoverCharacteristics([continuousID], for: service)
            }
            checkHID(peripheral)
        } else if characteristic.uuid == reportMap {
            timeout?.cancel()
            message = "已连接并读取手写笔服务。配对是否已保存，请以系统蓝牙设置为准。"
        }
    }

    private func systemPairing() {
        if requirePnP && !verified {
            cancel("无法核对手写笔型号，请重新查找。")
            return
        }
        timeout?.cancel()
        message = "蓝牙已连接，应用无法确认配对。请打开系统蓝牙设置，选择这支笔完成配对。"
    }
}

struct LenovoPenPairingView: View {
    let enabled: Bool
    @ObservedObject private var connection = LenovoPenConnection.shared

    var body: some View {
        Section("原装手写笔") {
            HStack {
                if connection.active {
                    Button("结束本次连接") { connection.stopByUser() }
                } else {
                    Button("查找原装笔") { connection.search() }
                        .disabled(!enabled)
                }
                Button("打开系统蓝牙设置") {
                    if let url = URL(string: "x-apple.systempreferences:com.apple.BluetoothSettings") {
                        NSWorkspace.shared.open(url)
                    }
                }
            }
            ForEach(connection.candidates) { candidate in
                Button("连接 \(candidate.name)（\(candidate.rssi) dBm）") {
                    connection.connect(candidate)
                }
                .disabled(!enabled)
            }
            Text(enabled ? connection.message : "请先打开上方的“手写笔”开关。")
                .font(.caption)
                .foregroundStyle(.secondary)
            if enabled && connection.needsBluetoothAccess {
                Button("打开蓝牙隐私设置") {
                    if let url = URL(string: "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Bluetooth") {
                        NSWorkspace.shared.open(url)
                    }
                }
            }
        }
        .onChange(of: enabled) { _, on in
            if !on { connection.cancel() }
        }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.screensDidSleepNotification)) { _ in
            connection.screenDidSleep()
        }
        .onDisappear { connection.leaveSettings() }
    }
}
