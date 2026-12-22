import Foundation

final class ServiceClient: NSObject, URLSessionTaskDelegate {
    let settings: AppSettings
    private(set) var endpoint: ServiceEndpoint?
    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.connectionProxyDictionary = ["HTTPEnable": 0, "HTTPSEnable": 0, "SOCKSEnable": 0]
        config.timeoutIntervalForRequest = 5
        config.timeoutIntervalForResource = 10
        return URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }()
    init(settings: AppSettings) { self.settings = settings }
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil) // Never carry a local capability across a redirect.
    }
    func connect(completion: @escaping (Result<ServiceEndpoint, Error>) -> Void) {
        do {
            let candidate = try ServiceEndpoint.load(from: settings.endpointFile)
            request(candidate, path: "/v1/identity") { result in
                switch result {
                case .success(let identity):
                    guard identity["boot_id"] as? String == candidate.bootID, identity["pid"] as? Int == candidate.pid else { completion(.failure(LocalError.invalidEndpoint)); return }
                    self.endpoint = candidate
                    completion(.success(candidate))
                case .failure(let error): completion(.failure(error))
                }
            }
        } catch { completion(.failure(error)) }
    }
    func request(path: String, body: [String: Any]? = nil, completion: @escaping (Result<[String: Any], Error>) -> Void) {
        guard let endpoint = endpoint else { completion(.failure(LocalError.serviceUnavailable)); return }
        request(endpoint, path: path, body: body, completion: completion)
    }
    func updatePlan(version:String,step:UpdateLaunchPlan.Step,completion:@escaping(Result<UpdateLaunchPlan,Error>)->Void) {
        DispatchQueue.global(qos:.utility).async {
            let find=Process(),pipe=Pipe()
            find.executableURL=URL(fileURLWithPath:"/bin/zsh")
            find.arguments=["-lic","command -v node"]
            find.standardOutput=pipe;find.standardError=FileHandle.nullDevice
            do {
                try find.run()
                DispatchQueue.global().asyncAfter(deadline:.now()+10){if find.isRunning {find.terminate()}}
                find.waitUntilExit()
                let output=String(data:pipe.fileHandleForReading.readDataToEndOfFile(),encoding:.utf8) ?? ""
                guard find.terminationStatus==0,output.utf8.count<4096,let last=output.split(separator:"\n").last,last.hasPrefix("/") else {throw LocalError.serviceUnavailable}
                let plan=try UpdateLaunchPlan.make(bundle:Bundle.main.bundleURL,root:self.settings.root,home:FileManager.default.homeDirectoryForCurrentUser,node:URL(fileURLWithPath:String(last)),version:version,step:step)
                DispatchQueue.main.async{completion(.success(plan))}
            } catch {DispatchQueue.main.async{completion(.failure(error))}}
        }
    }
    func stopForExit(limit:TimeInterval=60,completion:@escaping(Result<Void,Error>)->Void) {
        // Use our bundled trusted executable, never a model/server-provided command.
        let binary=Bundle.main.bundleURL.appendingPathComponent("Contents/Resources/backend/attention-backend")
        let process=Process()
        process.executableURL=binary
        process.arguments=["stop","--root-dir",settings.root.path,"--wait"]
        process.standardOutput=FileHandle.nullDevice;process.standardError=FileHandle.nullDevice
        process.environment=ProcessInfo.processInfo.environment.filter{["PATH","HOME","LANG","TMPDIR"].contains($0.key)}
        process.terminationHandler={ child in DispatchQueue.main.async {
            completion(child.terminationStatus==0 ? .success(()) : .failure(LocalError.serviceUnavailable))
        }}
        do {
            try process.run()
            DispatchQueue.global().asyncAfter(deadline:.now()+limit) {
                if process.isRunning {process.terminate()}
            }
        } catch {completion(.failure(error))}
    }
    func startBackground(completion: @escaping (Result<Void, Error>) -> Void) {
        let plan: BackgroundStartPlan
        do { plan=try BackgroundStartPlan.make(bundle:Bundle.main.bundleURL,root:settings.root,home:FileManager.default.homeDirectoryForCurrentUser) }
        catch {completion(.failure(error));return}
        let process = Process()
        process.standardOutput = FileHandle.nullDevice; process.standardError = FileHandle.nullDevice
        process.executableURL = plan.executable; process.arguments = plan.arguments
        process.terminationHandler = { process in
            if process.terminationStatus != 0, let fallback=plan.fallbackArguments {
                let boot=Process();boot.executableURL=plan.executable;boot.arguments=fallback
                boot.standardOutput=FileHandle.nullDevice;boot.standardError=FileHandle.nullDevice
                do {try boot.run();boot.waitUntilExit()} catch {}
            }
            self.waitForBackground(attempts:15,completion:completion)
        }
        do { try process.run() } catch { completion(.failure(error)) }
    }
    private func waitForBackground(attempts:Int,completion:@escaping(Result<Void,Error>)->Void) {
        DispatchQueue.main.asyncAfter(deadline:.now()+1) {
            self.connect {result in
                switch result {
                case .success: completion(.success(()))
                case .failure(let error):
                    if attempts>1 {self.waitForBackground(attempts:attempts-1,completion:completion)}
                    else {completion(.failure(error))}
                }
            }
        }
    }
    func exportLedger(completion: @escaping (Result<Data, Error>) -> Void) { exportData(path:"/v1/ledger/export",completion:completion) }
    private func exportData(path:String,completion: @escaping (Result<Data, Error>) -> Void) {
        guard let endpoint = endpoint, let url = URL(string: endpoint.origin + path) else {
            completion(.failure(LocalError.serviceUnavailable)); return
        }
        var request = URLRequest(url: url)
        request.setValue("Bearer " + endpoint.capability, forHTTPHeaderField: "Authorization")
        session.dataTask(with: request) { data, response, error in
            let result: Result<Data, Error>
            if let error = error { result = .failure(error) }
            else if let response = response as? HTTPURLResponse, response.statusCode == 200,
                    let data = data, data.count <= 128 * 1024 * 1024 { result = .success(data) }
            else { result = .failure(LocalError.invalidResponse) }
            DispatchQueue.main.async { completion(result) }
        }.resume()
    }
    private func request(_ endpoint: ServiceEndpoint, path: String, body: [String: Any]? = nil, completion: @escaping (Result<[String: Any], Error>) -> Void) {
        guard path.hasPrefix("/v1/"), !path.contains(".."), let url = URL(string: endpoint.origin + path), endpoint.contains(url) else { completion(.failure(LocalError.invalidEndpoint)); return }
        var request = URLRequest(url: url)
        request.httpMethod = body == nil ? "GET" : "POST"
        request.setValue("Bearer " + endpoint.capability, forHTTPHeaderField: "Authorization")
        request.setValue(endpoint.origin, forHTTPHeaderField: "Origin")
        if let body = body {
            request.httpBody = try? JSONSerialization.data(withJSONObject: body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        session.dataTask(with: request) { data, response, error in
            let result: Result<[String: Any], Error>
            if let error = error { result = .failure(error) }
            else if let response = response as? HTTPURLResponse, response.statusCode == 200, let data = data,
                    data.count <= 8 * 1024 * 1024, let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] { result = .success(object) }
            else { result = .failure(LocalError.invalidResponse) }
            DispatchQueue.main.async { completion(result) }
        }.resume()
    }
}
