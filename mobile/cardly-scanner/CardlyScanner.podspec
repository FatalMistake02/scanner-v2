require 'json'

package = JSON.parse(File.read(File.join(__dir__, 'package.json')))

Pod::Spec.new do |s|
  s.name = 'CardlyScanner'
  s.version = package['version']
  s.summary = package['description']
  s.homepage = 'https://cardlyapp.net'
  s.author = 'Cardly'
  s.license = { :type => package['license'], :file => 'LICENSE' }
  s.source = { :path => '.' }
  s.platform = :ios, '16.4'
  s.swift_version = '5.9'
  s.static_framework = true
  s.frameworks = 'CoreGraphics', 'CryptoKit', 'ImageIO'
  s.source_files = 'ios/*.swift', 'core/cardly.{cpp,h}'
  s.public_header_files = 'core/cardly.h'
  s.pod_target_xcconfig = {
    'DEFINES_MODULE' => 'YES',
    'CLANG_CXX_LANGUAGE_STANDARD' => 'c++17'
  }
  s.dependency 'ExpoModulesCore'
end
