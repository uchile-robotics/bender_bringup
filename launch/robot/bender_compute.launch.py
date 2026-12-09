from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, OrSubstitution, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare

# launch for the computer on top of bender: Nav2, MoveIt, the camera point cloud
# and the grasping pipeline.
# The hardware (ros2_control, lidar, joystick, twist_mux) runs on the raspi
# with bender_hardware.launch.py; do not launch it here too.

# realsense2_camera on the raspi publishes under /camera/camera/...
CAMERA_REMOTE = '/camera/camera'
# decompressed images, only on this computer
CAMERA_LOCAL = '/camera/local'


def include_robot_launch(launch_file, launch_arguments, condition=None):
    return IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            PathJoinSubstitution([
                FindPackageShare('bender_bringup'), 'launch', 'robot', launch_file
            ])
        ),
        launch_arguments=launch_arguments.items(),
        condition=condition
    )


def generate_launch_description():
    use_arms = LaunchConfiguration('use_arms')
    use_base = LaunchConfiguration('use_base')
    use_rviz = LaunchConfiguration('use_rviz')
    slam = LaunchConfiguration('slam')
    use_pointcloud = LaunchConfiguration('use_pointcloud')
    use_perception = LaunchConfiguration('use_perception')

    declare_use_arms = DeclareLaunchArgument(
        'use_arms', default_value='true',
        description='Start MoveIt (move_group). Needs use_arms:=true (and use_nero:=true) on the raspi'
    )
    declare_use_base = DeclareLaunchArgument(
        'use_base', default_value='true',
        description='Start localization and Nav2. Needs use_base:=true on the raspi'
    )
    declare_use_rviz = DeclareLaunchArgument(
        'use_rviz', default_value='true',
        description='Launch MoveIt RViz (only if use_arms is true)'
    )
    declare_slam = DeclareLaunchArgument(
        'slam', default_value='false',
        description='Build a map with slam_toolbox instead of localizing with AMCL'
    )
    declare_use_pointcloud = DeclareLaunchArgument(
        'use_pointcloud', default_value='true',
        description='Build /camera/points from the RGB-D images of the camera'
    )
    declare_use_perception = DeclareLaunchArgument(
        'use_perception', default_value='true',
        description='Start the segmentation and grasping nodes (needs use_pointcloud and use_arms)'
    )

    navigation = include_robot_launch(
        'bender_navigation.launch.py',
        {'slam': slam},
        condition=IfCondition(use_base)
    )

    # use_base le dice a MoveIt si la base está corriendo en la raspi: en ese caso
    # base_link cuelga de odom y no se publica el TF estático world -> base_link.
    moveit = include_robot_launch(
        'bender_moveit.launch.py',
        {'use_rviz': use_rviz, 'use_base': use_base},
        condition=IfCondition(use_arms)
    )

    # Only the compressed images cross the wifi. They are decompressed once here,
    # into /camera/local/..., and every node on this computer reads those.
    decompress_condition = IfCondition(OrSubstitution(use_pointcloud, use_perception))
    decompress = [
        Node(
            package='image_transport',
            executable='republish',
            name='camera_color_decompress',
            parameters=[{'in_transport': 'compressed', 'out_transport': 'raw'}],
            remappings=[
                ('in/compressed', f'{CAMERA_REMOTE}/color/image_raw/compressed'),
                ('out', f'{CAMERA_LOCAL}/color/image_raw'),
            ],
            condition=decompress_condition
        ),
        Node(
            package='image_transport',
            executable='republish',
            name='camera_depth_decompress',
            parameters=[{'in_transport': 'compressedDepth', 'out_transport': 'raw'}],
            remappings=[
                ('in/compressedDepth', f'{CAMERA_REMOTE}/aligned_depth_to_color/image_raw/compressedDepth'),
                ('out', f'{CAMERA_LOCAL}/aligned_depth_to_color/image_raw'),
            ],
            condition=decompress_condition
        ),
    ]
    # point_cloud_xyzrgb ignores the rgb/camera_info remap: it looks for camera_info next to
    # the image (/camera/local/color/camera_info). It only crosses the wifi once and is
    # republished here.
    camera_info_relay = Node(
        package='topic_tools',
        executable='relay',
        name='camera_color_info_relay',
        arguments=[f'{CAMERA_REMOTE}/color/camera_info', f'{CAMERA_LOCAL}/color/camera_info'],
        condition=decompress_condition
    )
    # The point cloud is built here so the heavy raw cloud never crosses the wifi.
    pointcloud = Node(
        package='depth_image_proc',
        executable='point_cloud_xyzrgb_node',
        name='point_cloud_xyzrgb',
        output='screen',
        remappings=[
            ('rgb/image_rect_color', f'{CAMERA_LOCAL}/color/image_raw'),
            ('rgb/camera_info', f'{CAMERA_REMOTE}/color/camera_info'),
            ('depth_registered/image_rect', f'{CAMERA_LOCAL}/aligned_depth_to_color/image_raw'),
            ('points', '/camera/points'),
        ],
        condition=IfCondition(use_pointcloud)
    )

    # Perception and grasping nodes from bender_manipulation/perception_stack.launch.py.
    # MoveIt and the camera driver are not included: MoveIt is started above and the
    # camera runs on the raspi (the cloud comes from the pointcloud node).
    perception_condition = IfCondition(use_perception)
    perception = [
        Node(
            package='bender_manipulation',
            executable='sam3_segment_node.py',
            name='sam3_segment_node',
            output='screen',
            emulate_tty=True,
            parameters=[{
                'prompt': 'yellow box',
                'color_topic': f'{CAMERA_LOCAL}/color/image_raw',
                'depth_topic': f'{CAMERA_LOCAL}/aligned_depth_to_color/image_raw',
                'camera_info_topic': f'{CAMERA_REMOTE}/color/camera_info',
            }],
            condition=perception_condition
        ),
        Node(
            package='bender_manipulation',
            executable='graspgen_pick_bridge_node.py',
            name='graspgen_pick_bridge_node',
            output='screen',
            emulate_tty=True,
            condition=perception_condition
        ),
        Node(
            package='bender_manipulation',
            executable='grasp_pick_node.py',
            name='grasp_pick_node',
            output='screen',
            emulate_tty=True,
            condition=perception_condition
        ),
    ]

    return LaunchDescription([
        declare_use_arms,
        declare_use_base,
        declare_use_rviz,
        declare_slam,
        declare_use_pointcloud,
        declare_use_perception,
        navigation,
        moveit,
        *decompress,
        camera_info_relay,
        pointcloud,
        *perception,
    ])
